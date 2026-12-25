from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from gridwright.cim import ancestors, cim_classes, feeder_to_cim, is_a
from gridwright.cim.mapping import DEVICE_CLASS
from gridwright.config import Settings
from gridwright.domain.enums import DeviceType, SwitchState
from gridwright.domain.network import Node, Section
from gridwright.importers.cyme import CymeImportResult
from gridwright.knowledge.service import KnowledgeService
from gridwright.main import create_app
from gridwright.rules.base import REGISTRY, RuleContext
from gridwright.rules.engine import catalogue, validate
from gridwright.rules.rulebook import builtin_rulebook
from gridwright.services.container import Services
from gridwright.store.memory import MemoryStore

FEEDER = "RVSD-11KV-000001"
CIM_RULES = [r for r in REGISTRY if r.startswith("CIM-")]


def _net(cyme_result: CymeImportResult):  # type: ignore[no-untyped-def]
    return next(n for n in cyme_result.networks if n.feeder_code == FEEDER)


def test_ontology_is_closed() -> None:
    classes = cim_classes()
    for c in classes.values():
        assert c.parent is None or c.parent in classes, c.name
        for a in c.associations:
            assert a.target in classes, f"{c.name}.{a.role} -> {a.target}"
    assert ancestors("Breaker") == [
        "Breaker",
        "ProtectedSwitch",
        "Switch",
        "ConductingEquipment",
        "Equipment",
        "PowerSystemResource",
        "IdentifiedObject",
    ]
    assert is_a("CableInfo", "AssetInfo") and not is_a("Fuse", "ProtectedSwitch")
    assert set(DEVICE_CLASS.values()) <= set(classes)
    assert all(set(r.cim_classes) <= set(classes) for r in builtin_rulebook().rules)


def test_feeder_to_cim(cyme_result: CymeImportResult) -> None:
    net = _net(cyme_result)
    feeder = next(f for f in cyme_result.hierarchy.feeders if f.code == FEEDER)
    model = feeder_to_cim(net, cyme_result.library, feeder)
    counts = model.counts()
    assert counts["Feeder"] == 1 and counts["EnergySource"] == 1 and counts["BaseVoltage"] == 1
    terminals = model.terminals_of()
    for o in model.of_class("ACLineSegment", "Breaker", "Fuse", "LoadBreakSwitch", "PowerTransformer"):
        nodes = {t.refs["ConnectivityNode"] for t in terminals[o.mrid]}
        assert len(terminals[o.mrid]) == 2 and len(nodes) == 2, o.source
    for tr in model.of_class("PowerTransformer"):
        ends = [e for e in model.of_class("PowerTransformerEnd") if e.refs["PowerTransformer"] == tr.mrid]
        assert sorted(e.attributes["endNumber"] for e in ends) == [1, 2]
    head = model.by_mrid()[str(model.of_class("Feeder")[0].refs["NormalHeadTerminal"])]
    assert model.by_mrid()[str(head.refs["ConductingEquipment"])].cls == "Breaker"
    # mRIDs are stable across runs, so exchanged models keep their identity.
    assert feeder_to_cim(net, cyme_result.library, feeder).objects[0].mrid == model.objects[0].mrid


def test_cim_rules_pass_on_a_clean_feeder_and_catch_violations(cyme_result: CymeImportResult) -> None:
    net = _net(cyme_result)
    clean = validate(RuleContext(net=net, library=cyme_result.library), CIM_RULES)
    assert {f.rule_id for f in clean.findings} <= {"CIM-005"}

    cable = next(d for d in net.devices if d.type is DeviceType.CABLE)
    broken = net.model_copy(
        update={
            "nodes": [*net.nodes, Node(id="LONELY")],
            "sections": [*net.sections, Section(id="LOOP", from_node="LONELY2", to_node="LONELY2")],
            "devices": [
                d.model_copy(update={"length_m": 0.0, "state": SwitchState.OPEN}) if d.uid == cable.uid else d
                for d in net.devices
            ],
        }
    )
    report = validate(RuleContext(net=broken, library=cyme_result.library), CIM_RULES)
    found = {f.rule_id for f in report.findings}
    assert {"CIM-002", "CIM-003", "CIM-007"} <= found
    fix = next(f for f in report.findings if f.rule_id == "CIM-007").fix
    assert fix == [{"op": "update_device", "type": "cable", "id": cable.id, "state": "closed"}]


def test_rules_name_their_cim_classes() -> None:
    rules = {r.id: r for r in catalogue()}
    assert rules["CIM-003"].references == ["cim:ACLineSegment", "cim:Conductor"]
    assert rules["PROT-002"].references == ["cim:Fuse", "cim:PowerTransformer"]
    assert all(r.references for r in rules.values()), [r.id for r in rules.values() if not r.references]


async def test_cim_in_the_knowledge_graph(services: Services) -> None:
    k = KnowledgeService(services)
    await k.build()
    assert k.chunks["cim:ACLineSegment"].kind == "cim"
    assert k.graph.edges["rule:CIM-003", "cim:ACLineSegment"]["relation"] == "governs"
    assert k.graph.edges["cim:Breaker", "cim:ProtectedSwitch"]["relation"] == "subclass_of"
    assert k.graph.edges["etype:cable", "cim:ACLineSegment"]["relation"] == "maps_to"
    hits = await k.search("which class is a cable segment between two terminals", kinds={"cim"})
    assert hits[0].id == "cim:ACLineSegment"


@pytest.fixture
def api(test_settings: Settings, seeded_store: MemoryStore) -> Iterator[TestClient]:
    with TestClient(create_app(test_settings, seeded_store, seed=False)) as c:
        yield c


def test_cim_api(api: TestClient) -> None:
    body = api.get(f"/api/v1/feeders/{FEEDER}/cim").json()
    assert body["counts"]["Feeder"] == 1 and body["objects"]
    only = api.get(f"/api/v1/feeders/{FEEDER}/cim", params={"cls": "Breaker"}).json()["objects"]
    assert only and all(o["cls"] == "Breaker" for o in only)
    rules = {r["id"]: r for r in api.get("/api/v1/rules").json()}
    assert rules["CIM-001"]["category"] == "cim" and rules["CIM-001"]["references"]
