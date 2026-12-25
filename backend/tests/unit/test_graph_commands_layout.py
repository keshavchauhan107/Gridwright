from __future__ import annotations

import pytest

from gridwright.design.builder import BuildResult
from gridwright.domain.commands import (
    AddDevice,
    AddNode,
    AddSection,
    CommandError,
    RemoveDevice,
    RemoveNode,
    RemoveSection,
    SetHead,
    UpdateDevice,
    UpdateNode,
    apply_batch,
    parse_commands,
)
from gridwright.domain.enums import DeviceType, Phase, SwitchState
from gridwright.domain.graph import NetworkGraph
from gridwright.domain.network import Device, Node, Section
from gridwright.importers.cyme import CymeImportResult
from gridwright.sld import auto_layout


def _feeder1(result: CymeImportResult):
    return next(n for n in result.networks if n.feeder_code == "RVSD-11KV-000001")


class TestGraph:
    def test_tree(self, cyme_result: CymeImportResult) -> None:
        g = NetworkGraph(_feeder1(cyme_result))
        assert g.order[0] == "N0"
        assert "S5" in g.open_sections
        assert "NT" not in g.energised_nodes  # beyond the open tie
        assert g.path_to_source("N4") == ["S4", "S3", "S2", "S1"]
        assert g.parent_section("S3") == "S2"
        assert set(g.downstream_sections("S2")) == {"S2", "S3", "S4"}
        assert g.leaves() == ["N4"]
        assert len(g.components()) == 1
        assert g.loop_sections == []
        assert [d.id for _, d in g.upstream_devices("S3", [DeviceType.BREAKER, DeviceType.FUSE])] == [
            "FU-3",
            "CB-1",
        ]

    def test_loop_detected(self, cyme_result: CymeImportResult) -> None:
        net = _feeder1(cyme_result)
        net.sections.append(Section(id="LOOP", from_node="N4", to_node="N1", phase=Phase.ABC))
        loops = NetworkGraph(net).loop_sections
        assert len(loops) == 1
        assert loops[0] in {"LOOP", "S2", "S3", "S4"}


class TestCommands:
    def test_apply_and_undo_restore_original(self, built: BuildResult) -> None:
        net = built.network
        head = net.head_node_id
        cmds = [
            AddNode(node=Node(id="X1", lonlat=(77.3, 28.7))),
            AddSection(section=Section(id="SX", from_node=head, to_node="X1", phase=Phase.A)),
            AddDevice(device=Device(id="SX", type=DeviceType.CABLE, section_id="SX", length_m=10)),
            UpdateDevice(type=DeviceType.CABLE, id="SX", length_m=12.5, label="new"),
            UpdateNode(id="X1", label="tap"),
        ]
        new, inverse = apply_batch(net, cmds)
        assert new.devices_on("SX")[0].length_m == 12.5
        back, _ = apply_batch(new, inverse)
        assert sorted(back.sections, key=lambda s: s.id) == sorted(net.sections, key=lambda s: s.id)
        assert {n.id for n in back.nodes} == {n.id for n in net.nodes}
        assert sorted(back.devices, key=lambda d: d.uid) == sorted(net.devices, key=lambda d: d.uid)

    def test_remove_section_restores_devices_and_loads(self, built: BuildResult) -> None:
        net = built.network
        load = net.loads[0]
        section_id = next(d.section_id for d in net.devices if d.id == load.device_id)
        new, inverse = apply_batch(net, [RemoveSection(id=section_id)])
        assert all(ld.device_id != load.device_id for ld in new.loads)
        back, _ = apply_batch(new, inverse)
        assert load in back.loads

    def test_batch_is_atomic(self, built: BuildResult) -> None:
        net = built.network
        with pytest.raises(CommandError, match="Command 1"):
            apply_batch(net, [AddNode(node=Node(id="OK")), RemoveNode(id="missing")])
        assert all(n.id != "OK" for n in net.nodes)

    @pytest.mark.parametrize(
        "cmd",
        [
            AddNode(node=Node(id="dup")),
            RemoveDevice(type=DeviceType.FUSE, id="nope"),
            SetHead(node_id="nope"),
        ],
    )
    def test_errors(self, built: BuildResult, cmd) -> None:
        net = built.network
        if isinstance(cmd, AddNode):
            net.nodes.append(Node(id="dup"))
        with pytest.raises(CommandError):
            apply_batch(net, [cmd])

    def test_guards(self, built: BuildResult) -> None:
        net = built.network
        with pytest.raises(CommandError, match="still has sections"):
            apply_batch(net, [RemoveNode(id=net.head_node_id)])
        with pytest.raises(CommandError, match="same node"):
            apply_batch(
                net,
                [AddSection(section=Section(id="Z", from_node=net.head_node_id, to_node=net.head_node_id))],
            )

    def test_explicit_none_clears_and_undo_restores(self, built: BuildResult) -> None:
        net = built.network
        dt = net.devices_of_type(DeviceType.TRANSFORMER)[0]
        new, inverse = apply_batch(net, [UpdateDevice(type=dt.type, id=dt.id, label=None)])
        assert next(d for d in new.devices if d.uid == dt.uid).label is None
        back, _ = apply_batch(new, inverse)
        assert next(d for d in back.devices if d.uid == dt.uid).label == dt.label

    def test_parse_commands(self) -> None:
        cmds = parse_commands(
            [
                {"op": "add_node", "node": {"id": "A"}},
                {"op": "update_device", "type": "switch", "id": "SW", "state": "open"},
            ]
        )
        assert isinstance(cmds[0], AddNode)
        assert isinstance(cmds[1], UpdateDevice) and cmds[1].state is SwitchState.OPEN


class TestLayout:
    def test_tidy_tree(self, built: BuildResult) -> None:
        """The SLD's node anchors still form a tidy tree: children below, parent over its children."""
        net = built.network
        d = auto_layout(net)
        pos = d.node_anchors()
        assert set(pos) == {n.id for n in net.nodes}
        assert pos[net.head_node_id][1] == 0
        g = NetworkGraph(net)
        for parent, edges in g.children.items():
            xs = [pos[e.downstream][0] for e in edges]
            assert min(xs) <= pos[parent][0] <= max(xs) or len(edges) > 1
            assert all(pos[e.downstream][1] > pos[parent][1] for e in edges)
