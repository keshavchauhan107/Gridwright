"""The feeder as it stands while it is drawn: what feeds each node, with which voltage and phases."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator

from gridwright.domain.commands import Editor
from gridwright.domain.enums import DeviceType, EquipmentType, Phase
from gridwright.domain.equipment import Equipment, EquipmentLibrary
from gridwright.domain.network import Device, Section


class Topology:
    """A snapshot of an editor's network, walked from its head whatever is open or closed."""

    def __init__(self, editor: Editor, library: EquipmentLibrary, nominal_kv: float | None) -> None:
        self.head = editor.head_node_id
        self.sections = editor.sections
        self.library = library
        self.nominal_kv = nominal_kv
        self.at: dict[str, list[Section]] = {}  # node -> the sections that end there
        for s in editor.sections.values():
            self.at.setdefault(s.from_node, []).append(s)
            self.at.setdefault(s.to_node, []).append(s)
        self.on: dict[str, list[Device]] = {}  # section -> its devices
        for d in editor.devices.values():
            self.on.setdefault(d.section_id, []).append(d)
        self.fed_by: dict[
            str, tuple[str, str]
        ] = {}  # node -> (the section that feeds it, the node before it)
        seen = {self.head}
        queue = deque(seen)
        while queue:
            node = queue.popleft()
            for s in self.at.get(node, ()):
                other = s.to_node if s.from_node == node else s.from_node
                if other not in seen:
                    seen.add(other)
                    self.fed_by[other] = (s.id, node)
                    queue.append(other)

    def reached(self, node: str) -> bool:
        return node == self.head or node in self.fed_by

    def far_end(self, section: Section) -> str:
        """The section's end away from the source."""
        for end in (section.to_node, section.from_node):
            if self.fed_by.get(end, ("", ""))[0] == section.id:
                return end
        return section.to_node

    def near_end(self, section: Section) -> str:
        far = self.far_end(section)
        return section.from_node if far == section.to_node else section.to_node

    def path(self, node: str) -> Iterator[tuple[str, str]]:
        """(section, node before it) from ``node`` back to the head."""
        while node in self.fed_by:
            step = self.fed_by[node]
            yield step
            node = step[1]

    def beyond(self, node: str) -> tuple[list[str], list[str]]:
        """The nodes and sections fed through ``node``, not counting itself."""
        nodes: list[str] = []
        sections: list[str] = []
        stack = [node]
        while stack:
            here = stack.pop()
            for s in self.at.get(here, ()):
                other = s.to_node if s.from_node == here else s.from_node
                if self.fed_by.get(other) == (s.id, here):
                    nodes.append(other)
                    sections.append(s.id)
                    stack.append(other)
        return nodes, sections

    def record(self, device: Device) -> Equipment | None:
        """The device's library record."""
        etype = EquipmentType.for_device(device.type)
        return self.library.get(etype, device.equipment_id) if etype and device.equipment_id else None

    def transformer_before(self, node: str) -> tuple[Device, Equipment] | None:
        """The nearest transformer between ``node`` and the source, with its record."""
        for section_id, _ in self.path(node):
            for d in self.on.get(section_id, ()):
                if d.type is DeviceType.TRANSFORMER and (record := self.record(d)):
                    return d, record
        return None

    def supply(self, node: str) -> tuple[float | None, Phase]:
        """The voltage at a node (kV between phases) and its phases."""
        fed = self.fed_by.get(node)
        phase = self.sections[fed[0]].phase if fed else Phase.ABC
        before = self.transformer_before(node)
        low = before[1].params.get("secondary_kv") if before else None
        kv = float(low) if isinstance(low, int | float) and low > 0 else self.nominal_kv
        return kv, phase if phase.size else Phase.ABC
