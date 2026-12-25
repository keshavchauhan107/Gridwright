"""Topology analysis of a feeder network.

Sections are edges; a section that carries an open switching device is *open* and does not conduct.
The energised topology is traversed breadth-first from the head node, which yields the radial tree
(parent section of every node, depth, downstream sets) used by rules, layout and load flow.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from gridwright.domain.enums import DeviceType
from gridwright.domain.network import Device, FeederNetwork, Section


@dataclass(frozen=True, slots=True)
class TreeEdge:
    """A section oriented in the direction of power flow."""

    section_id: str
    upstream: str
    downstream: str


@dataclass
class NetworkGraph:
    net: FeederNetwork
    sections: dict[str, Section] = field(init=False)
    devices_by_section: dict[str, list[Device]] = field(init=False)
    adjacency: dict[str, list[tuple[str, str]]] = field(init=False)  # node -> [(section, other node)]
    open_sections: set[str] = field(init=False)
    # radial tree (closed topology from the head node)
    parent: dict[str, TreeEdge] = field(init=False)  # node -> edge feeding it
    depth: dict[str, int] = field(init=False)
    order: list[str] = field(init=False)  # BFS order of energised nodes
    children: dict[str, list[TreeEdge]] = field(init=False)
    loop_sections: list[str] = field(init=False)  # closed sections that close a loop

    def __post_init__(self) -> None:
        net = self.net
        self.sections = {s.id: s for s in net.sections}
        self.devices_by_section = defaultdict(list)
        for d in net.devices:
            self.devices_by_section[d.section_id].append(d)
        self.adjacency = defaultdict(list)
        for s in net.sections:
            self.adjacency[s.from_node].append((s.id, s.to_node))
            self.adjacency[s.to_node].append((s.id, s.from_node))
        self.open_sections = {
            sid
            for sid, devs in self.devices_by_section.items()
            if any(d.type.is_switching and d.is_open for d in devs)
        }
        self._build_tree()

    # ------------------------------------------------------------------ construction
    def _build_tree(self) -> None:
        self.parent, self.depth, self.order = {}, {}, []
        self.children = defaultdict(list)
        self.loop_sections = []
        head = self.net.head_node_id
        if head not in self.adjacency and head not in {n.id for n in self.net.nodes}:
            return
        visited_sections: set[str] = set()
        self.depth[head] = 0
        self.order.append(head)
        queue = deque([head])
        while queue:
            node = queue.popleft()
            for sid, other in self.adjacency.get(node, []):
                if sid in visited_sections or sid in self.open_sections:
                    continue
                visited_sections.add(sid)
                if other in self.depth:
                    self.loop_sections.append(sid)
                    continue
                edge = TreeEdge(sid, node, other)
                self.parent[other] = edge
                self.children[node].append(edge)
                self.depth[other] = self.depth[node] + 1
                self.order.append(other)
                queue.append(other)

    # ------------------------------------------------------------------ queries
    @property
    def energised_nodes(self) -> set[str]:
        return set(self.depth)

    def all_nodes(self) -> set[str]:
        nodes = {n.id for n in self.net.nodes}
        for s in self.net.sections:
            nodes.add(s.from_node)
            nodes.add(s.to_node)
        return nodes

    def components(self) -> list[set[str]]:
        """Connected components including open sections (physical connectivity)."""
        seen: set[str] = set()
        result: list[set[str]] = []
        for start in sorted(self.all_nodes()):
            if start in seen:
                continue
            comp: set[str] = set()
            stack = [start]
            while stack:
                n = stack.pop()
                if n in comp:
                    continue
                comp.add(n)
                stack.extend(o for _, o in self.adjacency.get(n, []) if o not in comp)
            seen |= comp
            result.append(comp)
        return result

    def section_edge(self, section_id: str) -> TreeEdge | None:
        """The tree orientation of a section (None for open, loop or de-energised sections)."""
        s = self.sections.get(section_id)
        if s is None:
            return None
        for node in (s.to_node, s.from_node):
            edge = self.parent.get(node)
            if edge and edge.section_id == section_id:
                return edge
        return None

    def parent_section(self, section_id: str) -> str | None:
        edge = self.section_edge(section_id)
        if edge is None:
            return None
        up = self.parent.get(edge.upstream)
        return up.section_id if up else None

    def path_to_source(self, node_id: str) -> list[str]:
        """Section ids from the node up to the head node (nearest first)."""
        path: list[str] = []
        node = node_id
        while node in self.parent:
            edge = self.parent[node]
            path.append(edge.section_id)
            node = edge.upstream
        return path

    def downstream_nodes(self, node_id: str) -> list[str]:
        result: list[str] = []
        stack = [node_id]
        while stack:
            n = stack.pop()
            result.append(n)
            stack.extend(e.downstream for e in self.children.get(n, []))
        return result

    def downstream_sections(self, section_id: str) -> list[str]:
        edge = self.section_edge(section_id)
        if edge is None:
            return []
        result = [section_id]
        for n in self.downstream_nodes(edge.downstream):
            result.extend(e.section_id for e in self.children.get(n, []))
        return result

    def leaves(self) -> list[str]:
        return [n for n in self.order if not self.children.get(n) and n != self.net.head_node_id]

    def devices(self, section_id: str, *types: DeviceType) -> list[Device]:
        devs = self.devices_by_section.get(section_id, [])
        return [d for d in devs if not types or d.type in types]

    def upstream_devices(self, section_id: str, types: Iterable[DeviceType]) -> list[tuple[str, Device]]:
        """Devices of the given types on this section and every section up to the source."""
        wanted = set(types)
        edge = self.section_edge(section_id)
        chain = [section_id] + (self.path_to_source(edge.upstream) if edge else [])
        return [(sid, d) for sid in chain for d in self.devices_by_section.get(sid, []) if d.type in wanted]
