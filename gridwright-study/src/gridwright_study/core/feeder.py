"""The platform network as a study model: orientation, phases, voltage levels and element chains.

Input is a ``network.schema.json`` FeederNetwork (a dict) and the equipment it references. Nothing here talks to
OpenDSS; :mod:`gridwright_study.core.export` turns this model into DSS commands.

Conventions taken from the platform (``backend/src/gridwright/analysis/loadflow.py`` and ``domain/graph.py``):

* The feeder is a tree from ``head_node_id``. A section whose switching device is open does not conduct.
* A node's phases are its feeding section's phases that also exist upstream ("NONE" = inherit).
* A load sits at the downstream node of the section that carries its ``spot_load`` device. When that section
  carries a transformer, the downstream node is on the transformer's secondary side, so the load is on LV.

Unlike the platform's sweep, transformers are real elements: the voltage level changes across them.
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from gridwright_study.config import load_defaults

SQRT3 = math.sqrt(3.0)
CONDUCTORS = {"cable", "overhead_line"}
SWITCHING = {"breaker", "switch", "fuse", "recloser", "sectionalizer"}
DER_TYPES = {"pv", "bess", "generator"}  # shunt devices with their ratings in attributes (gridwright.domain.der)
LOCATION_ORDER = {"from": 0, "body": 1, "to": 2}
PHASE_NUM = {"A": 1, "B": 2, "C": 3}


def phase_set(code: str | None) -> tuple[str, ...]:
    if not code or code == "NONE":
        return ()
    return tuple(p for p in "ABC" if p in code)


@dataclass
class Assumption:
    element: str
    field: str
    value: Any
    source: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "element": self.element,
            "field": self.field,
            "value": self.value,
            "source": self.source,
            "reason": self.reason,
        }


@dataclass
class SectionInfo:
    id: str
    from_node: str
    to_node: str
    phases: tuple[str, ...]
    devices: list[dict[str, Any]]
    upstream: str | None = None  # node the power comes from (None = not reached from the head)
    downstream: str | None = None
    energised: bool = False  # reached from the head with switches as they are

    @property
    def reversed(self) -> bool:
        return self.upstream == self.to_node


@dataclass
class Feeder:
    """Topology and electrical context of one feeder."""

    code: str
    head: str
    kvll: float
    raw: dict[str, Any]
    equipment: dict[tuple[str, str], dict[str, Any]]
    sections: dict[str, SectionInfo] = field(default_factory=dict)
    node_phases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    node_kv_ln: dict[str, float] = field(default_factory=dict)  # base voltage line-to-neutral, kV
    node_lonlat: dict[str, tuple[float, float]] = field(default_factory=dict)
    node_label: dict[str, str] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)  # nodes in breadth-first order from the head (all reachable)
    energised: set[str] = field(default_factory=set)
    # device ids are unique only per type (a fuse and a cable may share one): keyed by uid "<type>:<id>"; look a
    # device up with device(), which also takes a bare id
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    device_section: dict[str, str] = field(default_factory=dict)  # uid -> section id
    device_ids: dict[str, list[str]] = field(default_factory=dict)  # bare id -> uids
    loads: list[dict[str, Any]] = field(default_factory=list)
    unreachable_sections: list[str] = field(default_factory=list)
    assumptions: list[Assumption] = field(default_factory=list)

    # ------------------------------------------------------------------ helpers
    @property
    def lonlat(self) -> tuple[float, float] | None:
        """Where the feeder is: its head node, or any node with a position."""
        return self.node_lonlat.get(self.head) or next(iter(self.node_lonlat.values()), None)

    @property
    def frequency_hz(self) -> float:
        """Nominal frequency of the source (50 Hz when the network does not say)."""
        return float((self.raw.get("source") or {}).get("frequency_hz") or 50.0)

    def item(self, device: dict[str, Any]) -> dict[str, Any] | None:
        eid = device.get("equipment_id")
        if not eid:
            return None
        return self.equipment.get((device["type"], eid))

    def assume(self, element: str, field_name: str, value: Any, key: str, reason: str) -> None:
        self.assumptions.append(Assumption(element, field_name, value, f"defaults/assumptions.yaml#{key}", reason))

    def downstream_nodes(self, start: str) -> set[str]:
        """Nodes fed through ``start`` (inclusive), over the oriented tree."""
        children: dict[str, list[str]] = {}
        for s in self.sections.values():
            if s.upstream and s.downstream:
                children.setdefault(s.upstream, []).append(s.downstream)
        out, queue = {start}, deque([start])
        while queue:
            for nxt in children.get(queue.popleft(), []):
                if nxt not in out:
                    out.add(nxt)
                    queue.append(nxt)
        return out

    def device(self, ident: str, prefer: str | None = None) -> dict[str, Any] | None:
        """A device by uid ("fuse:F1") or bare id ("F1"); a bare id shared by several types gives ``prefer``'s type,
        else a non-conductor (protective, transformer, load) before a conductor."""
        if ident in self.devices:
            return self.devices[ident]
        uids = self.device_ids.get(ident) or []
        if not uids:
            return None
        if prefer and f"{prefer}:{ident}" in self.devices:
            return self.devices[f"{prefer}:{ident}"]
        uids = sorted(uids, key=lambda u: u.split(":", 1)[0] in CONDUCTORS)
        return self.devices[uids[0]]

    def section_of(self, ident: str, prefer: str | None = None) -> str | None:
        dev = self.device(ident, prefer)
        return dev["section_id"] if dev else None

    def load_node(self, load: dict[str, Any]) -> str | None:
        sid = self.section_of(load["device_id"], "spot_load")
        sec = self.sections.get(sid) if sid else None
        return sec.downstream if sec else None


def _is_open(device: dict[str, Any]) -> bool:
    return device["type"] in SWITCHING and device.get("state") == "open"


def transformer_phase_count(feeder: Feeder, device: dict[str, Any], section_phases: int) -> int:
    """Phases of a transformer unit: the equipment's (or ``1P``/``3P`` in its id), never more than the section's."""
    item = feeder.item(device) or {}
    n = item.get("phases")
    if not n:
        m = re.match(r"(\d)P", device.get("equipment_id") or "")
        if not m:
            m = re.search(r"-(\d)P-", device.get("equipment_id") or "")
        n = int(m.group(1)) if m else section_phases
    return max(1, min(int(n), section_phases))


def transformer_secondary_kv(feeder: Feeder, device: dict[str, Any]) -> float:
    """Nameplate secondary voltage (kV) of a transformer: params, else parsed from the id, else a default."""
    item = feeder.item(device) or {}
    secondary = (item.get("params") or {}).get("secondary_kv")
    eid = device.get("equipment_id") or ""
    if not secondary:
        m = re.search(r"/(\d+(?:\.\d+)?)\s*(KV|V)", eid, re.IGNORECASE)
        if m:
            secondary = float(m.group(1)) / (1 if m.group(2).upper() == "KV" else 1000)
    if not secondary:
        secondary = float(load_defaults()["transformer"].get("secondary_kv", 0.433))
        feeder.assume(
            device["id"],
            "secondary_kv",
            secondary,
            "transformer.secondary_kv",
            f"no secondary voltage for transformer equipment {eid or '(none)'}",
        )
    return float(secondary)


def secondary_kv_ln(secondary_kv: float, n_phases: int) -> float:
    """A single-phase unit's secondary is its winding voltage (LN); a polyphase one is given line-to-line."""
    return secondary_kv if n_phases == 1 else secondary_kv / SQRT3


def build_feeder(network: dict[str, Any], equipment: list[dict[str, Any]]) -> Feeder:
    """Orient the feeder from its head and work out node phases and voltage levels."""
    source = network.get("source") or {}
    kvll = float(source.get("kvll") or 11.0)
    feeder = Feeder(
        code=network["feeder_code"],
        head=network.get("head_node_id") or source.get("node_id"),
        kvll=kvll,
        raw=network,
        equipment={(e["type"], e["id"]): e for e in equipment},
    )
    if not feeder.head:
        from gridwright_study.errors import InvalidRequest

        raise InvalidRequest("The network has no head node")
    for node in network.get("nodes", []):
        if node.get("lonlat"):
            feeder.node_lonlat[node["id"]] = (float(node["lonlat"][0]), float(node["lonlat"][1]))
        if node.get("label"):
            feeder.node_label[node["id"]] = node["label"]

    by_section: dict[str, list[dict[str, Any]]] = {}
    for d in network.get("devices", []):
        by_section.setdefault(d["section_id"], []).append(d)
        uid = f"{d['type']}:{d['id']}"
        feeder.devices[uid] = d
        feeder.device_section[uid] = d["section_id"]
        feeder.device_ids.setdefault(d["id"], []).append(uid)
    for devs in by_section.values():
        devs.sort(key=lambda d: LOCATION_ORDER.get(d.get("location", "body"), 1))

    adjacency: dict[str, list[str]] = {}
    for s in network.get("sections", []):
        info = SectionInfo(
            s["id"], s["from_node"], s["to_node"], phase_set(s.get("phase")), by_section.get(s["id"], [])
        )
        feeder.sections[s["id"]] = info
        adjacency.setdefault(info.from_node, []).append(info.id)
        adjacency.setdefault(info.to_node, []).append(info.id)

    # Orientation and reach: BFS over every section (open switches included, so ties can be closed in a
    # scenario), and a second pass that marks what is energised with switches as they are. Open sections wait until
    # every closed path is used up: a normally-open point inside the feeder must not decide which way power flows.
    seen = {feeder.head}
    feeder.order = [feeder.head]
    feeder.node_phases[feeder.head] = ("A", "B", "C")
    feeder.node_kv_ln[feeder.head] = kvll / SQRT3
    queue = deque([feeder.head])
    waiting: deque[tuple[str, str]] = deque()  # (node, open section)
    while queue or waiting:
        if queue:
            node = queue.popleft()
            candidates = []
            for sid in adjacency.get(node, []):
                if any(_is_open(d) for d in feeder.sections[sid].devices):
                    waiting.append((node, sid))
                else:
                    candidates.append(sid)
        else:
            node, sid = waiting.popleft()
            candidates = [sid]
        for sid in candidates:
            sec = feeder.sections[sid]
            if sec.upstream is not None:
                continue
            other = sec.to_node if sec.from_node == node else sec.from_node
            if other in seen:
                continue  # closes a loop; left out of the tree like the platform does
            sec.upstream, sec.downstream = node, other
            up_phases = feeder.node_phases[node]
            phases = tuple(p for p in (sec.phases or up_phases) if p in up_phases) or up_phases
            sec.phases = phases
            kv_ln = feeder.node_kv_ln[node]
            for d in sec.devices:
                if d["type"] == "transformer":
                    n_t = transformer_phase_count(feeder, d, len(phases))
                    phases = phases[:n_t]
                    kv_ln = secondary_kv_ln(transformer_secondary_kv(feeder, d), n_t)
            feeder.node_phases[other] = phases
            feeder.node_kv_ln[other] = kv_ln
            seen.add(other)
            feeder.order.append(other)
            queue.append(other)

    loops = [s.id for s in feeder.sections.values() if s.upstream is None and s.from_node in seen and s.to_node in seen]
    for sid in loops:  # loop-closing sections between reached nodes: keep them, oriented arbitrarily
        sec = feeder.sections[sid]
        sec.upstream, sec.downstream = sec.from_node, sec.to_node
        sec.phases = tuple(
            p
            for p in (sec.phases or ("A", "B", "C"))
            if p in feeder.node_phases[sec.from_node] and p in feeder.node_phases[sec.to_node]
        )
    feeder.unreachable_sections = [s.id for s in feeder.sections.values() if s.upstream is None]

    energised = {feeder.head}
    queue = deque([feeder.head])
    while queue:
        node = queue.popleft()
        for sid in adjacency.get(node, []):
            sec = feeder.sections[sid]
            if sec.upstream is None or any(_is_open(d) for d in sec.devices):
                continue
            other = sec.to_node if sec.from_node == node else sec.from_node
            sec.energised = True
            if other not in energised:
                energised.add(other)
                queue.append(other)
    feeder.energised = energised
    feeder.loads = list(network.get("loads", []))
    return feeder
