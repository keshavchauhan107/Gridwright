"""SLD document 2.0 (docs/sld-document.md): render, sync, legacy conversion, drawn geometry, service and API."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gridwright.config import Settings
from gridwright.core.errors import ConflictError
from gridwright.design.builder import BuildResult
from gridwright.domain.commands import AddDevice, RemoveDevice, apply_batch
from gridwright.domain.enums import DeviceLocation, DeviceType, SwitchState
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.formats.nahb import NahbDocument, json_schemas, nahb_bytes, read_nahb
from gridwright.formats.nahb.crypto import seal, unseal
from gridwright.importers.cim import import_cim
from gridwright.importers.cyme import CymeImportResult
from gridwright.main import create_app
from gridwright.services.container import Services
from gridwright.sld import (
    DiagramMappingError,
    SldSource,
    Underlay,
    annotate,
    plan,
    relayout,
    render,
)
from gridwright.sld.document import (
    GRID,
    DiagramFile,
    Element,
    EquipmentRef,
    Junction,
    JunctionLayout,
    Placement,
    Wire,
    symbol_catalogue,
    wire_id,
)
from gridwright.sld.geometry import BusHint, ElementHint, GeometryHints, diagram_from_geometry
from gridwright.sld.layout import COLUMN, auto_layout
from gridwright.sld.render import bar_directions, from_legacy, load_document
from gridwright.store.memory import MemoryStore

REPO = Path(__file__).resolve().parents[3]
CODE = "RVSD-11KV-000001"


# ------------------------------------------------------------------------------------------ helpers
def _net() -> FeederNetwork:
    """A head node, a busbar node B with two branches, a cable section, a load and a tie (loop)."""
    return FeederNetwork(
        feeder_code="F",
        head_node_id="A",
        source=Source(id="SRC", node_id="A"),
        nodes=[Node(id=n) for n in "ABCDE"],
        sections=[
            Section(id="AB", from_node="A", to_node="B"),
            Section(id="BC", from_node="B", to_node="C"),
            Section(id="BD", from_node="B", to_node="D"),
            Section(id="DE", from_node="D", to_node="E"),
        ],
        devices=[
            Device(id="CB", type=DeviceType.BREAKER, section_id="AB", location=DeviceLocation.FROM),
            Device(id="AB", type=DeviceType.CABLE, section_id="AB", length_m=100),
            Device(id="T1", type=DeviceType.TRANSFORMER, section_id="BC", location=DeviceLocation.TO),
            Device(id="F1", type=DeviceType.FUSE, section_id="BD", location=DeviceLocation.FROM),
            Device(id="L1", type=DeviceType.SPOT_LOAD, section_id="DE"),
        ],
        loads=[CustomerLoad(device_id="L1", customer_id="C1", kva=50)],
    )


def _element(d: DiagramFile, ref: str) -> Element:
    return next(e for e in d.elements if e.ref == ref)


def _delete(d: DiagramFile, element_id: str) -> DiagramFile:
    """What the editor does on delete: the element, its placement and the wires at its pins go."""
    d.elements = [e for e in d.elements if e.id != element_id]
    d.layout.pop(element_id, None)
    d.wires = [w for w in d.wires if not any(end.startswith(f"{element_id}.") for end in w.ends)]
    return d


def _wire(a: str, b: str) -> Wire:
    return Wire(id=wire_id(a, b), ends=(a, b))


def _orthogonal_on_grid(d: DiagramFile) -> None:
    points = d.points()
    for w in d.wires:
        assert w.path and len(w.path) >= 2, w.id
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(w.path, w.path[1:], strict=False)), (
            w.id,
            w.path,
        )
        for end, at in ((w.ends[0], w.path[0]), (w.ends[1], w.path[-1])):
            drawn = points.end(end, at)
            assert drawn is not None and abs(drawn[0] - at[0]) < 1e-6 and abs(drawn[1] - at[1]) < 1e-6, (
                w.id,
                end,
            )
            if "." in end:
                assert at[0] % GRID == 0 and at[1] % GRID == 0, (w.id, end, at)


def _crossings(d: DiagramFile) -> list[tuple[str, str]]:
    """Wires that cross or run over each other anywhere but in a shared end."""
    lines = [
        (w.id, tuple(sorted((a, b))))
        for w in d.wires
        for a, b in zip(w.path or [], (w.path or [])[1:], strict=False)
    ]
    out = []
    for i, (one, (a, b)) in enumerate(lines):
        for other, (c, e) in lines[i + 1 :]:
            low = (max(a[0], c[0]), max(a[1], c[1]))
            high = (min(b[0], e[0]), min(b[1], e[1]))
            if one == other or low[0] > high[0] or low[1] > high[1]:
                continue
            if low != high or not (low in (a, b) and low in (c, e)):
                out.append((one, other))
    return out


def _saved(net: FeederNetwork, edited: DiagramFile) -> tuple[FeederNetwork, DiagramFile, list[str]]:
    """What a save does: plan, apply, store the annotated drawing reconciled with the new network."""
    result = plan(net, edited)
    stored = render(result.target, annotate(edited, result).stamp(source=SldSource.USER))
    return result.target, stored, result.summary


# ------------------------------------------------------------------------------------------ catalogue, schemas
def test_vendored_symbols_match_the_published_catalogue() -> None:
    """gridwright/sld/symbols.json is a copy of docs/nahb-schema/sld-symbols.json (generated by the editor)."""
    published = json.loads((REPO / "docs" / "nahb-schema" / "sld-symbols.json").read_text(encoding="utf-8"))
    assert symbol_catalogue() == published
    assert len(published["symbols"]) >= 100 and published["grid"] == GRID


def test_published_schemas_match_the_models() -> None:
    """docs/nahb-schema is generated (``gridwright schemas``); keep it in step."""
    folder = REPO / "docs" / "nahb-schema"
    for name, schema in json_schemas().items():
        assert json.loads((folder / name).read_text(encoding="utf-8")) == json.loads(json.dumps(schema)), name
    sld = json_schemas()["sld.schema.json"]
    assert sld["additionalProperties"] is True and "labelOffset" in sld["$defs"]["Element"]["properties"]


# ------------------------------------------------------------------------------------------ render
class TestRender:
    def test_every_device_is_drawn_with_refs_and_library_params(
        self, built: BuildResult, library: Any
    ) -> None:
        net = built.network
        d = render(net, None, library)
        assert d.reference_errors() == [] and d.source is SldSource.AUTO and d.feeder_code == net.feeder_code
        symbols = {dv.uid for dv in net.devices if not dv.type.is_conductor}
        assert {e.ref for e in d.elements} == symbols | {f"source:{net.source.id}"}  # type: ignore[union-attr]
        assert set(d.node_anchors()) == {n.id for n in net.nodes}
        assert {w.ref for w in d.wires} - {None} == {f"section:{s.id}" for s in net.sections}
        dt = next(dv for dv in net.devices if dv.type is DeviceType.TRANSFORMER)
        element = _element(d, dt.uid)
        record = library.get("transformer", dt.equipment_id)
        assert element.kind == "transformer-2w" and element.equipment is not None
        assert element.equipment.id == dt.equipment_id and element.params is not None
        assert element.params["S"] == pytest.approx(record.rated_kva / 1000)

    def test_pins_on_grid_and_wires_orthogonal(self, built: BuildResult) -> None:
        _orthogonal_on_grid(render(built.network))

    def test_kinds_states_and_mirrors(self) -> None:
        net = _net()
        net.devices += [
            Device(id="QS", type=DeviceType.SWITCH, section_id="BC", state=SwitchState.OPEN,
                   attributes={"cim_type": "Disconnector"}),
            Device(id="G1", type=DeviceType.SPOT_LOAD, section_id="BC", attributes={"der": True}),
        ]  # fmt: skip
        d = render(net)
        assert _element(d, "switch:QS").kind == "disconnector" and _element(d, "switch:QS").state == {
            "open": True
        }
        assert _element(d, "spot_load:G1").kind == "generator"
        assert _element(d, "fuse:F1").state == {"blown": False}
        assert _element(d, "source:SRC").kind == "grid-source"
        assert _element(d, "spot_load:L1").params == {"P": 0.045, "cosphi": 0.9}
        assert all(e.id.replace("_", "").replace("-", "").isalnum() for e in d.elements)
        assert not plan(net, d).commands

    def test_loops_islands_and_parallel_sections(self) -> None:
        net = FeederNetwork(
            feeder_code="L",
            head_node_id="A",
            nodes=[Node(id=n) for n in "ABCDXY"],
            sections=[
                Section(id="AB", from_node="A", to_node="B"),
                Section(id="AC", from_node="A", to_node="C"),
                Section(id="BD", from_node="B", to_node="D"),
                Section(id="CD", from_node="C", to_node="D"),  # closes the loop
                Section(id="CD2", from_node="C", to_node="D"),  # parallel, bare
                Section(id="XY", from_node="X", to_node="Y"),  # island
            ],
            devices=[Device(id="T", type=DeviceType.SWITCH, section_id="CD", state=SwitchState.OPEN)],
        )
        d = render(net)
        assert d.reference_errors() == []
        assert d.layout[_element(d, "switch:T").id].rot in (90, 270)  # drawn across, below the loop
        anchors = d.node_anchors()
        assert min(anchors["X"][0], anchors["Y"][0]) > max(anchors[n][0] for n in "ABCD")
        assert len({w.id for w in d.wires}) == len(d.wires)
        _orthogonal_on_grid(d)
        assert not plan(net, d).commands

    def test_auto_render_is_stable_and_relayout_keeps_drawing_items(self, built: BuildResult) -> None:
        net = built.network
        d = render(net)
        assert render(net, d).dump() == d.dump()
        d.annotations = [{"id": "a1", "type": "text", "at": [0, -100], "text": "Feeder"}]
        d.elements.append(Element(id="M1", kind="energy-meter"))
        d.layout["M1"] = Placement(at=(-200, 0))
        again = relayout(net, d.stamp(source=SldSource.USER))
        assert again.source is SldSource.AUTO and again.annotations == d.annotations
        assert any(e.id == "M1" for e in again.elements) and again.layout["M1"].at == (-200, 0)

    def test_unknown_base_format_fields_round_trip(self) -> None:
        d = render(_net())
        raw = d.dump()
        raw["meta"]["symbolStandard"] = "ansi"
        raw["elements"][0]["pinLabels"] = {"t1": "1"}
        raw["elements"][0]["future"] = {"x": 1}
        raw["wires"][0]["label"] = "L1"
        raw["tags"] = [{"path": "a/b", "type": "bool"}]
        assert DiagramFile.model_validate(raw).dump() == raw

    def test_user_positions_survive_network_edits(self, built: BuildResult) -> None:
        net = built.network
        d = render(net).stamp(source=SldSource.USER)
        moved = d.elements[3]
        d.layout[moved.id] = Placement(
            at=(d.layout[moved.id].at[0] + 400, d.layout[moved.id].at[1] + 200), rot=90
        )
        fuse = next(dv for dv in net.devices if dv.type is DeviceType.FUSE)
        section = next(s for s in net.sections if s.id == fuse.section_id)
        new = Device(id="NEW-SW", type=DeviceType.SWITCH, section_id=section.id)
        edited, _ = apply_batch(net, [AddDevice(device=new), RemoveDevice(type=fuse.type, id=fuse.id)])

        result = render(edited, d)
        assert result.source is SldSource.USER and result.reference_errors() == []
        assert result.layout[moved.id] == d.layout[moved.id]
        assert fuse.uid not in {e.ref for e in result.elements}
        added = _element(result, new.uid)
        upstream = result.node_anchors()[section.from_node]
        at = result.layout[added.id].at
        assert abs(at[0] - upstream[0]) <= COLUMN and 0 < at[1] - upstream[1] <= 300
        assert not plan(edited, result).commands


class TestVerticalBusbars:
    def net(self) -> FeederNetwork:
        """A - BUS 1 with three branches: a transformer, a line to a second busbar, a load."""
        nodes = {"B": "BUS 1", "D": "BUS 2"}
        ends = ("AB", "BC", "BD", "BE", "DF", "DG")
        return FeederNetwork(
            feeder_code="V",
            head_node_id="A",
            source=Source(id="SRC", node_id="A"),
            nodes=[Node(id=n, label=nodes.get(n)) for n in "ABCDEFG"],
            sections=[Section(id=s, from_node=s[0], to_node=s[1]) for s in ends],
            devices=[
                Device(id="CB", type=DeviceType.BREAKER, section_id="AB"),
                Device(id="T1", type=DeviceType.TRANSFORMER, section_id="BC", location=DeviceLocation.TO),
                Device(id="BD", type=DeviceType.CABLE, section_id="BD", length_m=100),
                Device(id="L1", type=DeviceType.SPOT_LOAD, section_id="BE", location=DeviceLocation.TO),
            ],
        )

    def test_branches_leave_it_sideways_and_do_not_cross(self) -> None:
        net = self.net()
        d = auto_layout(net, vertical={"B"})
        assert bar_directions(d) == {"B": "vertical", "D": "horizontal"}
        bus = next(b for b in d.buses if b.ref == "node:B")
        bar = bus.layout
        assert bar is not None
        anchors = d.node_anchors()
        assert (
            min(anchors[n][0] for n in "CDEFG") >= bar.at[0] + COLUMN
        )  # everything it feeds is to its right
        taps = {}
        for w in d.wires:
            assert w.path is not None
            if w.ref in ("section:BC", "section:BD", "section:BE") and w.path[0][0] == bar.at[0]:
                assert w.path[1][1] == w.path[0][1] and w.path[1][0] > w.path[0][0]  # leaves it to the right
                taps[w.ref] = w.path[0][1]
        assert taps["section:BC"] > taps["section:BD"] > taps["section:BE"]  # the nearest branch lowest
        top, bottom = bar.at[1] - bar.span / 2, bar.at[1] + bar.span / 2
        assert all(top < y < bottom for y in taps.values())
        supply = next(w for w in d.wires if w.ref == "section:AB" and bus.id in w.ends)
        assert supply.path is not None and supply.path[-1] == (bar.at[0], top)
        assert _crossings(d) == [] and d.reference_errors() == []
        _orthogonal_on_grid(d)
        assert not plan(net, d).commands

    def test_a_bar_without_branches_and_one_at_the_head(self) -> None:
        net = FeederNetwork(
            feeder_code="V",
            head_node_id="A",
            source=Source(id="SRC", node_id="A"),
            nodes=[Node(id="A", label="BUS 1"), Node(id="B", label="BUS 2")],
            sections=[Section(id="AB", from_node="A", to_node="B")],
        )
        d = auto_layout(net, vertical={"A", "B"})
        assert bar_directions(d) == {"A": "vertical", "B": "vertical"}
        assert all(b.layout is not None and b.layout.span > 0 for b in d.buses)
        assert _crossings(d) == []
        _orthogonal_on_grid(d)

    def test_any_busbar_of_a_feeder_can_stand_upright(self, built: BuildResult) -> None:
        net = built.network
        buses = set(bar_directions(render(net)))
        assert len(buses) > 3
        for upright in ({n} for n in sorted(buses)):
            assert _crossings(auto_layout(net, vertical=upright)) == []
        d = auto_layout(net, vertical=buses)
        assert set(bar_directions(d).values()) == {"vertical"} and _crossings(d) == []
        _orthogonal_on_grid(d)
        at = [place.at for place in d.layout.values()]
        assert len(set(at)) == len(at) and not plan(net, d).commands

    def test_loops_and_loads_at_the_bar_itself(self) -> None:
        net = self.net()
        net.sections.append(Section(id="CG", from_node="C", to_node="G"))
        net.sections.append(Section(id="BG", from_node="B", to_node="G"))
        net.devices.append(
            Device(id="L2", type=DeviceType.SPOT_LOAD, section_id="AB", location=DeviceLocation.TO)
        )
        net.devices.append(Device(id="T", type=DeviceType.SWITCH, section_id="BG", state=SwitchState.OPEN))
        d = auto_layout(net, vertical={"B", "G"})
        assert d.reference_errors() == []
        _orthogonal_on_grid(d)
        assert not plan(net, d).commands

    def test_the_automatic_layout_keeps_it_upright(self) -> None:
        net = self.net()
        d = auto_layout(net, vertical={"B"})
        assert render(net, d).dump() == d.dump()
        load = Device(id="L9", type=DeviceType.SPOT_LOAD, section_id="DF", location=DeviceLocation.TO)
        edited, _ = apply_batch(net, [AddDevice(device=load)])
        assert bar_directions(render(edited, d))["B"] == "vertical"
        # laid out afresh, a diagram somebody arranged by hand is drawn the usual way
        placed = d.model_copy(deep=True).stamp(source=SldSource.USER)
        assert bar_directions(render(edited, placed))["B"] == "vertical"
        assert bar_directions(relayout(net, placed))["B"] == "horizontal"

    async def test_the_service_turns_bars_and_says_how_they_were(self, services: Services) -> None:
        assert services.sld is not None
        view = await services.sld.get(CODE)
        node = next(iter(bar_directions(view.diagram)))
        assert await services.sld.draw_bars(CODE, {node: "vertical", "gone": "vertical"}) == {
            node: "horizontal",
            "gone": None,
        }
        after = await services.sld.get(CODE)
        assert bar_directions(after.diagram)[node] == "vertical" and after.revision == view.revision + 1
        await services.sld.draw_bars(CODE, {node: "vertical"})  # it is already: not stored again
        assert (await services.sld.get(CODE)).revision == after.revision
        await services.sld.draw_bars(CODE, {node: "horizontal"})  # taken back
        assert (await services.sld.get(CODE)).diagram.dump()["buses"] == view.diagram.dump()["buses"]

    async def test_in_a_placed_diagram_it_turns_where_it_is(self, services: Services) -> None:
        assert services.sld is not None
        view = await services.sld.get(CODE)
        placed = view.diagram.model_copy(deep=True).stamp(source=SldSource.USER)
        await services.store.save_diagram(placed)
        node = next(iter(bar_directions(placed)))
        bar = next(b for b in placed.buses if b.ref == f"node:{node}")
        joint = next(
            j for j in placed.junctions if j.ref and len([w for w in placed.wires if j.id in w.ends]) == 2
        )
        assert joint.ref is not None and joint.layout is not None and bar.layout is not None
        end = joint.ref.split(":", 1)[1]
        assert await services.sld.draw_bars(CODE, {node: "vertical", end: None}) == {
            node: "horizontal",
            end: None,
        }
        doc = (await services.sld.get(CODE)).diagram
        turned = next(b for b in doc.buses if b.ref == bar.ref)
        assert turned.layout is not None and turned.layout.rot == 90 and turned.layout.at == bar.layout.at
        new = next(b for b in doc.buses if b.ref == joint.ref)  # the junction is a busbar now
        assert new.layout is not None and new.layout.at == joint.layout.at and not new.layout.rot
        assert doc.source is SldSource.USER and doc.layout == placed.layout and doc.reference_errors() == []
        assert not plan(await services.networks.get(CODE), doc).commands


# ------------------------------------------------------------------------------------------ sync
class TestSync:
    def test_invariant_on_synthetic_feeders(self, built: BuildResult, cyme_result: CymeImportResult) -> None:
        for net in [built.network, *cyme_result.networks, _net()]:
            d = render(net, None, cyme_result.library)
            assert plan(net, d).commands == [], net.feeder_code
            assert plan(net, DiagramFile.model_validate(d.dump())).commands == []

    def test_invariant_on_a_cim_import(self, cim_export: Path) -> None:
        for net in import_cim(cim_export).networks:
            assert plan(net, render(net)).commands == [], net.feeder_code

    def test_layout_only_edits_change_nothing(self) -> None:
        net = _net()
        d = render(net)
        cb = _element(d, "breaker:CB")
        d.layout[cb.id] = Placement(at=(990, 990), rot=90, mirror=True, scale=1.5)
        cb.color, cb.label_offset = "red", (10, 0)
        d.wires[0].path = None
        d.annotations = [{"id": "t", "at": [0, 0], "text": "note"}]
        d.sheets = [{"id": "s1", "paper": "A3", "orientation": "landscape", "at": [0, 0], "scale": 1}]
        assert plan(net, d).commands == []

    def test_rename(self) -> None:
        net = _net()
        d = render(net)
        _element(d, "breaker:CB").name = "CB-MAIN"
        after, stored, summary = _saved(net, d)
        assert summary == ["Updated breaker CB: label = CB-MAIN"]
        assert next(x for x in after.devices if x.id == "CB").label == "CB-MAIN"
        assert _element(stored, "breaker:CB").name == "CB-MAIN"

    def test_toggle_open_and_blown(self) -> None:
        net = _net()
        d = render(net)
        _element(d, "breaker:CB").state = {"open": True}
        _element(d, "fuse:F1").state = {"blown": True}
        after, _, summary = _saved(net, d)
        assert len(summary) == 2
        assert all(x.state is SwitchState.OPEN for x in after.devices if x.id in ("CB", "F1"))

    def test_delete_a_symbol(self) -> None:
        net = _net()
        d = render(net)
        after, stored, summary = _saved(net, _delete(d, _element(d, "breaker:CB").id))
        assert summary == ["Removed breaker CB"]  # the cable keeps section AB
        assert {s.id for s in after.sections} == {s.id for s in net.sections}
        assert stored.reference_errors() == [] and not plan(after, stored).commands

    def test_delete_the_only_symbol_of_a_section(self) -> None:
        net = _net()
        d = render(net)
        after, _, summary = _saved(net, _delete(d, _element(d, "transformer:T1").id))
        assert "Removed section BC" in summary and "BC" not in {s.id for s in after.sections}
        assert all(x.id != "T1" for x in after.devices)

    def test_place_a_symbol_on_a_wire(self) -> None:
        net = _net()
        d = render(net)
        fuse = _element(d, "fuse:F1")
        wire = next(w for w in d.wires if f"{fuse.id}.t2" in w.ends)
        d.wires.remove(wire)
        d.elements.append(Element(id="QS1", kind="disconnector", name="QS1"))
        d.layout["QS1"] = Placement(at=(500, 500))
        d.wires += [_wire(f"{fuse.id}.t2", "QS1.t1"), _wire("QS1.t2", wire.ends[1])]
        after, stored, summary = _saved(net, d)
        added = next(x for x in after.devices if x.type is DeviceType.SWITCH)
        assert summary == [f"Added switch {added.id} on section BD"]
        assert added.attributes.get("cim_type") == "Disconnector" and added.location is DeviceLocation.TO
        assert _element(stored, added.uid).id == "QS1"  # the new symbol now refers to its device
        assert stored.layout["QS1"].at == (500, 500) and not plan(after, stored).commands

    def test_draw_a_new_branch(self) -> None:
        net = _net()
        d = render(net)
        bus = next(b for b in d.buses if b.ref == "node:B")
        d.elements += [
            Element(id="NB", kind="breaker"),
            Element(id="NL", kind="load", name="L9", params={"P": 0.1}),
        ]
        d.junctions.append(Junction(id="J9", layout=JunctionLayout(at=(600, 400))))
        d.layout |= {"NB": Placement(at=(600, 300)), "NL": Placement(at=(600, 450))}
        d.wires += [_wire(bus.id, "NB.t1"), _wire("NB.t2", "J9"), _wire("J9", "NL.t_top")]
        after, stored, summary = _saved(net, d)
        ops = [line.split()[0] + " " + line.split()[1] for line in summary]
        assert ops.count("Added node") == 2 and ops.count("Added section") == 2
        assert "Added breaker" in ops and "Added spot_load" in ops and "Added load" in ops
        load = next(ld for ld in after.loads if ld.device_id.endswith("L9"))
        assert load.kva == pytest.approx(111.111, abs=0.01)
        breaker = next(x for x in after.devices if x.id.endswith("NB"))
        section = next(s for s in after.sections if s.id == breaker.section_id)
        assert section.from_node == "B"  # runs away from the head
        assert next(j for j in stored.junctions if j.id == "J9").ref is not None
        assert stored.layout["NB"].at == (600, 300) and not plan(after, stored).commands

    def test_place_a_load_or_capacitor_on_a_node(self) -> None:
        net = _net()
        d = render(net)
        node_c = next(j for j in d.junctions if j.ref == "node:C")
        d.elements += [Element(id="LX", kind="load"), Element(id="CX", kind="shunt-capacitor")]
        d.wires += [_wire(node_c.id, "LX.t_top"), _wire(node_c.id, "CX.t1")]
        after, stored, summary = _saved(net, d)
        assert sum(line.startswith("Added node") for line in summary) == 2
        assert sum(line.startswith("Added section") for line in summary) == 2
        assert any(line.startswith("Added shunt_capacitor") for line in summary)
        assert any(line.startswith("Added load") for line in summary)
        assert not plan(after, stored).commands

    def test_move_a_wire_end_to_another_node(self) -> None:
        net = _net()
        d = render(net)
        node_d = next(j for j in d.junctions if j.ref == "node:D").id
        node_c = next(j for j in d.junctions if j.ref == "node:C").id
        wire = next(w for w in d.wires if node_d in w.ends and w.ref == "section:BD")
        wire.ends = tuple(node_c if e == node_d else e for e in wire.ends)  # type: ignore[assignment]
        after, _, summary = _saved(net, d)
        assert summary[:2] == ["Removed section BD", "Added section BD (B to C)"]
        assert any(line.startswith("Added fuse F1") for line in summary)
        assert next(s for s in after.sections if s.id == "BD").to_node == "C"

    def test_drawing_only_symbols(self) -> None:
        net = _net()
        d = render(net)
        cb = _element(d, "breaker:CB")
        wire = next(w for w in d.wires if f"{cb.id}.t2" in w.ends)
        d.wires.remove(wire)
        other = next(e for e in wire.ends if e != f"{cb.id}.t2")
        d.elements += [
            Element(id="CT1", kind="ct"),
            Element(id="E1", kind="earth"),
            Element(id="R1", kind="protective-relay"),
        ]
        d.wires += [_wire(f"{cb.id}.t2", "CT1.t1"), _wire("CT1.t2", other)]
        assert plan(net, d).commands == []  # a two-pin drawing-only symbol is passed through
        stored = render(net, d.stamp(source=SldSource.USER))
        assert {"CT1", "E1", "R1"} <= {e.id for e in stored.elements}
        assert any("CT1.t1" in w.ends for w in stored.wires)

    def test_changed_equipment_is_applied(self) -> None:
        net = _net()
        d = render(net)
        _element(d, "breaker:CB").equipment = EquipmentRef(type="breaker", id="11KV_3P_1250A")
        assert plan(net, d).summary == ["Updated breaker CB: equipment_id = 11KV_3P_1250A"]

    def test_unmappable_diagrams_are_rejected(self) -> None:
        net = _net()
        d = render(net)
        d.wires.append(Wire(id="bad", ends=("nowhere", "breaker_CB.t9")))
        with pytest.raises(DiagramMappingError) as info:
            plan(net, d)
        assert info.value.status_code == 422 and info.value.details["problems"]
        loop = render(net)
        cb = _element(loop, "breaker:CB").id
        bus = next(b for b in loop.buses if b.ref == "node:B").id
        loop.wires = [w for w in loop.wires if f"{cb}.t1" not in w.ends] + [_wire(bus, f"{cb}.t1")]
        with pytest.raises(DiagramMappingError, match="cannot be mapped"):
            plan(net, loop)  # both pins of the breaker on node B


@pytest.mark.mdb
def test_invariant_on_the_real_feeders() -> None:
    """Every training feeder: ``plan(net, render(net))`` yields no commands (needs NET.mdb and the Access driver)."""
    from tests.integration.test_real_mdb import EQP, NET, _driver_available

    if not (EQP.is_file() and NET.is_file() and _driver_available()):
        pytest.skip("needs EQP.mdb and NET.mdb in 'training data/' and the Access ODBC driver")
    from gridwright.importers.cyme import import_cyme

    real = import_cyme(EQP, NET)
    for net in real.networks:
        d = render(net, None, real.library)
        assert d.reference_errors() == [] and plan(net, d).commands == [], net.feeder_code


# ------------------------------------------------------------------------------------------ legacy 1.0
def _legacy(source: str) -> dict[str, Any]:
    return {
        "format": "gridplan.sld", "format_version": "1.0.0", "feeder_code": "F", "source": source, "revision": 4,
        "coordinate_system": {"id": "SLD-GRID", "units": "diagram", "y_axis": "down", "grid": 20},
        "elements": [
            {"id": "source:SRC", "kind": "grid-source", "ref": "source:SRC", "at": [0, -60]},
            {"id": "breaker:CB", "kind": "breaker", "ref": "breaker:CB", "at": [0, 40]},
            {"id": "transformer:T1", "kind": "transformer-2w", "ref": "transformer:T1", "at": [-80, 160], "rot": 90},
            {"id": "fuse:F1", "kind": "fuse", "ref": "fuse:F1", "at": [80, 140]},
            {"id": "spot_load:L1", "kind": "load", "ref": "spot_load:L1", "at": [80, 300]},
        ],
        "buses": [{"id": "bus:B", "node": "B", "at": [0, 100], "span": 240}],
        "junctions": [{"id": f"j:{n}", "node": n, "at": at} for n, at in
                      (("A", [0, 0]), ("C", [-80, 260]), ("D", [80, 200]), ("E", [80, 240]))],
        "wires": [
            {"id": "w1", "ends": [{"id": "source:SRC", "terminal": "t1"}, {"id": "j:A"}]},
            {"id": "w2", "ends": [{"id": "j:A"}, {"id": "breaker:CB", "terminal": "t1"}], "section": "AB"},
            {"id": "w3", "ends": [{"id": "breaker:CB", "terminal": "t2"}, {"id": "bus:B"}], "section": "AB"},
            {"id": "w4", "ends": [{"id": "bus:B"}, {"id": "transformer:T1", "terminal": "t1"}], "section": "BC",
             "route": [[-80, 100]]},
            {"id": "w5", "ends": [{"id": "transformer:T1", "terminal": "t2"}, {"id": "j:C"}], "section": "BC"},
            {"id": "w6", "ends": [{"id": "bus:B"}, {"id": "fuse:F1", "terminal": "t1"}], "section": "BD"},
            {"id": "w7", "ends": [{"id": "fuse:F1", "terminal": "t2"}, {"id": "j:D"}], "section": "BD"},
            {"id": "w8", "ends": [{"id": "j:D"}, {"id": "j:E"}], "section": "DE"},
            {"id": "w9", "ends": [{"id": "j:E"}, {"id": "spot_load:L1", "terminal": "t1"}], "section": "DE"},
        ],
    }  # fmt: skip


class TestLegacy:
    def test_placed_diagram_keeps_its_pins(self) -> None:
        d = from_legacy(_legacy("user"))
        assert d.source is SldSource.USER and d.revision == 4 and d.reference_errors() == []
        cb = _element(d, "breaker:CB")
        assert d.terminal_point(cb, "t1") == pytest.approx((0, 20)) and d.terminal_point(
            cb, "t2"
        ) == pytest.approx((0, 60))
        source = _element(d, "source:SRC")
        assert d.terminal_point(source, "t_bottom") == pytest.approx((0, -40))
        load = _element(d, "spot_load:L1")
        assert d.terminal_point(load, "t_top") == pytest.approx((80, 280))
        wire = next(w for w in d.wires if w.ref == "section:BC" and "bus_B" in w.ends)
        assert wire.path is not None and wire.path[1] == (-80, 100)
        assert plan(_net(), d).commands == []  # it still draws the same network
        assert render(_net(), d).layout[cb.id] == d.layout[cb.id]

    def test_auto_and_sketch_are_laid_out_again(self) -> None:
        for source in ("auto", "sketch"):
            d = load_document(_legacy(source))
            assert d.source is SldSource.AUTO and d.elements == [] and d.revision == 4
            rendered = render(_net(), d)
            assert rendered.elements and plan(_net(), rendered).commands == []

    def test_nahb_1_1_diagram_entries_are_converted(self, cyme_result: CymeImportResult) -> None:
        net = cyme_result.networks[0]
        doc = NahbDocument(hierarchy=cyme_result.hierarchy, networks=[net], equipment=cyme_result.library)
        legacy = {**_legacy("user"), "feeder_code": net.feeder_code}
        name = f"diagrams/{net.feeder_code}.sld.json"
        data = unseal(nahb_bytes(doc))
        src = zipfile.ZipFile(io.BytesIO(data))
        manifest = json.loads(src.read("manifest.json"))
        manifest |= {"format_version": "1.1.0", "diagrams": {net.feeder_code: name}}
        manifest.pop("diagram_format")
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as zf:
            for info in src.infolist():
                body = json.dumps(manifest).encode() if info.filename == "manifest.json" else src.read(info)
                zf.writestr(info, body)
            zf.writestr(name, json.dumps(legacy))
        (diagram,) = read_nahb(io.BytesIO(seal(out.getvalue()))).diagrams
        assert (
            diagram.feeder_code == net.feeder_code and diagram.source is SldSource.USER and diagram.elements
        )


# ------------------------------------------------------------------------------------------ drawn geometry
def _drawn_network() -> FeederNetwork:
    return FeederNetwork(
        feeder_code="D",
        head_node_id="N1",
        nodes=[Node(id="N1"), Node(id="N2"), Node(id="N3"), Node(id="N4")],
        sections=[
            Section(id="S1", from_node="N1", to_node="N2"),
            Section(id="S2", from_node="N2", to_node="N3"),
            Section(id="S3", from_node="N2", to_node="N4"),
        ],
        devices=[
            Device(id="CB", type=DeviceType.BREAKER, section_id="S1"),
            Device(id="DT", type=DeviceType.TRANSFORMER, section_id="S2", location=DeviceLocation.TO),
            Device(id="C", type=DeviceType.CABLE, section_id="S3", length_m=120),
        ],
    )


class TestGeometry:
    def test_symbols_follow_the_drawing(self) -> None:
        """A breaker drawn horizontally is turned so its pins meet the wires as drawn."""
        net = _drawn_network()
        hints = GeometryHints(
            elements={
                "breaker:CB": ElementHint(at=(200, 100), terminals=[(180, 100), (220, 100)]),
                "transformer:DT": ElementHint(at=(300, 200), terminals=[(300, 160), (300, 240)]),
            },
            buses={"N2": BusHint(at=(300, 100), span=120)},
            junctions={"N1": (100, 100), "N3": (300, 280), "N4": (420, 300)},
            polylines=[[(220, 100), (240, 100)], [(360, 100), (420, 100), (420, 300)]],
        )
        underlay = Underlay(href="/x.png", width=10, height=10, scale=0.5)
        d = diagram_from_geometry(net, hints, underlay=underlay)
        assert d.source is SldSource.SKETCH and d.underlay == underlay and d.reference_errors() == []
        cb = _element(d, "breaker:CB")
        t1, t2 = d.terminal_point(cb, "t1"), d.terminal_point(cb, "t2")
        assert t1 == pytest.approx((180, 100), abs=0.1) and t2 == pytest.approx(
            (220, 100), abs=0.1
        )  # t1 faces N1
        dt = _element(d, "transformer:DT")
        assert d.terminal_point(dt, "t1") == pytest.approx((300, 160), abs=0.1)
        cable = next(w for w in d.wires if w.ref == "section:S3")
        assert cable.path is not None and (420, 100) in cable.path  # the wire follows the traced ink
        assert plan(net, d).commands == []

    def test_untraced_wires_get_one_orthogonal_bend(self) -> None:
        net = _drawn_network()
        hints = GeometryHints(junctions={"N1": (0, 0), "N2": (100, 100), "N3": (300, 300), "N4": (500, 100)})
        d = diagram_from_geometry(net, hints)
        for w in d.wires:
            assert w.path is not None
            assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(w.path, w.path[1:], strict=False))


# ------------------------------------------------------------------------------------------ service and API
class TestService:
    async def test_get_stores_and_follows_edits(self, services: Services) -> None:
        sld = services.sld
        assert sld is not None
        assert await services.store.get_diagram(CODE) is None
        first = await sld.get(CODE)
        stored = await services.store.get_diagram(CODE)
        assert stored is not None and stored.dump() == first.diagram.dump() and first.revision == 0
        assert (await sld.get(CODE)).revision == 0  # nothing changed: not stored again

        moved = first.diagram.model_copy(deep=True)
        eid = moved.elements[0].id
        moved.layout[eid] = Placement(at=(1000.0, 1000.0))
        saved = await sld.save(CODE, moved, base_revision=first.revision)
        assert saved.diagram.source is SldSource.USER and saved.revision == 1 and not saved.network_changed
        with pytest.raises(ConflictError):
            await sld.save(CODE, moved, base_revision=first.revision)

        net = await services.networks.get(CODE)
        dt = next(d for d in net.devices if d.type is DeviceType.TRANSFORMER)
        await services.networks.apply(CODE, [{"op": "remove_device", "type": "transformer", "id": dt.id}])
        after = await sld.get(CODE)
        assert dt.uid not in {e.ref for e in after.diagram.elements} and after.revision == 2
        assert after.diagram.layout[eid].at == (1000.0, 1000.0)

    async def test_save_applies_network_edits_with_undo(self, services: Services) -> None:
        assert services.sld is not None
        view = await services.sld.get(CODE)
        d = view.diagram.model_copy(deep=True)
        switch = next(e for e in d.elements if e.state is not None and "open" in e.state)
        switch.state = {"open": not switch.state["open"]}  # type: ignore[index]
        saved = await services.sld.save(CODE, d, base_revision=view.revision)
        assert saved.network_changed and saved.commands == 1 and saved.record_id is not None
        assert saved.findings is not None
        device = next(x for x in (await services.networks.get(CODE)).devices if x.uid == switch.ref)
        assert device.is_open == switch.state["open"]  # type: ignore[index]
        await services.networks.undo(CODE)
        device = next(x for x in (await services.networks.get(CODE)).devices if x.uid == switch.ref)
        assert device.is_open != switch.state["open"]  # type: ignore[index]
        again = await services.sld.get(CODE)
        assert next(e for e in again.diagram.elements if e.ref == switch.ref).state == {
            "open": device.is_open
        }

    async def test_diagram_over_a_drawing_is_laid_out_again(self, services: Services) -> None:
        """The drawing and the SLD over it stay in the sketch review; the SLD view shows a clean diagram."""
        assert services.sld is not None
        first = await services.sld.get(CODE)
        drawn = first.diagram.model_copy(deep=True).stamp(
            source=SldSource.SKETCH, underlay=Underlay(href="/drawing.png", width=10, height=10)
        )
        drawn.layout[drawn.elements[0].id] = Placement(at=(1000.0, 1000.0))
        await services.store.save_diagram(drawn)
        view = await services.sld.get(CODE)
        assert view.diagram.source is SldSource.AUTO and view.diagram.underlay is None
        assert view.diagram.layout == first.diagram.layout and view.revision == drawn.revision + 1


@pytest.fixture
def client(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_api(client: TestClient) -> None:
    api = f"/api/v1/feeders/{CODE}"
    view = client.get(f"{api}/sld").json()
    assert set(view) == {"feeder_code", "revision", "diagram"}
    d = view["diagram"]
    assert d["version"] == "1" and d["meta"]["gridplan"]["format_version"] == "2.0.0"
    eid = d["elements"][0]["id"]
    d["layout"][eid]["at"] = [20, 20]
    saved = client.put(f"{api}/sld", json={"diagram": d, "base_revision": view["revision"]})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert {"feeder_code", "revision", "diagram", "network_changed", "commands", "summary"} <= set(body)
    assert body["diagram"]["meta"]["gridplan"]["source"] == "user" and body["commands"] == 0
    assert client.put(f"{api}/sld", json={"diagram": d, "base_revision": view["revision"]}).status_code == 409
    bad = json.loads(json.dumps(body["diagram"]))
    bad["wires"].append({"id": "x", "ends": ["nowhere", "also-nowhere"]})
    rejected = client.put(f"{api}/sld", json={"diagram": bad, "base_revision": body["revision"]})
    assert rejected.status_code == 422 and "problems" in rejected.text
    relaid = client.post(f"{api}/sld/layout").json()
    assert (
        relaid["diagram"]["meta"]["gridplan"]["source"] == "auto"
        and relaid["revision"] == body["revision"] + 1
    )
    symbols = client.get("/api/v1/sld/symbols").json()
    assert {s["id"] for s in symbols["symbols"]} >= {"breaker", "transformer-2w", "load"}
    xml = client.get(f"{api}/cim.xml").text
    assert "cim:DiagramObject" in xml


def test_nahb_files_carry_diagrams(client: TestClient) -> None:
    api = f"/api/v1/feeders/{CODE}"
    view = client.get(f"{api}/sld").json()
    d = view["diagram"]
    d["layout"][d["elements"][0]["id"]]["at"] = [500, 500]
    assert client.put(f"{api}/sld", json={"diagram": d, "base_revision": view["revision"]}).status_code == 200
    exported = client.get("/api/v1/files/nahb/export", params={"feeders": CODE})
    doc = read_nahb(io.BytesIO(exported.content))
    (diagram,) = doc.diagrams
    assert diagram.feeder_code == CODE and diagram.layout[d["elements"][0]["id"]].at == (500, 500)
    imported = client.post(
        "/api/v1/files/nahb/import", params={"overwrite": True}, files={"file": ("x.nahb", exported.content)}
    )
    assert imported.status_code == 200 and imported.json()["diagrams"] == 1


def test_an_unwired_new_symbol_waits_on_the_drawing_until_it_is_connected() -> None:
    """A device symbol placed on the drawing but wired to nothing is not an island in the network: it is
    reported, kept on the drawing (also when the network changes and the drawing is rebuilt), and added once
    it is wired."""
    net = _net()
    d = render(net)
    d.elements.append(Element(id="QF9", kind="breaker"))
    d.layout["QF9"] = Placement(at=(900.0, 900.0))
    result = plan(net, d)
    assert result.commands == []
    assert any("QF9" in note and "not connected" in note for note in result.notes)
    # a network edit elsewhere rebuilds the drawing: the waiting symbol stays where it was put
    _element(d, "breaker:CB").name = "CB-MAIN"
    net2, stored, summary = _saved(net, d)
    assert summary and any(dev.uid == "breaker:CB" and dev.label == "CB-MAIN" for dev in net2.devices)
    waiting = next(e for e in stored.elements if e.id == "QF9")
    assert waiting.ref is None and stored.layout["QF9"].at == (900.0, 900.0)
    # wired from node D: now it is a device
    d_item = next(i for i in stored.node_items() if i.ref == "node:D")
    stored.wires.append(_wire(d_item.id, "QF9.t1"))
    result = plan(net2, stored)
    added = [c.model_dump() for c in result.commands if c.op == "add_device"]
    assert [a["device"]["type"] for a in added] == [DeviceType.BREAKER]
    assert not result.notes
