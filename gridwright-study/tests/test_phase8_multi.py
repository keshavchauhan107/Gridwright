"""Phase 8: several feeders of one substation in one study (``gridwright_study.core.multifeeder``)."""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

import pytest

from gridwright_study.config import get_settings
from gridwright_study.core.engine import Engine
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import build_feeder
from gridwright_study.core.multifeeder import SUBSTATION_KEY, feeder_figures, merge, original_id, split_result
from gridwright_study.studies.contingency_n1 import contingency
from gridwright_study.studies.powerflow import node_load_kw

PLATFORM = Path(__file__).resolve().parents[1] / "var" / "platform"
# Two neighbouring feeders of one substation, and two CIM feeders joined by a normally-open tie, exported into
# var/platform (tools/export_platform_feeders.py). Set the codes, comma-separated, to run these tests on your data.
ASHB = os.environ.get("GRIDWRIGHT_STUDY_TEST_PAIR", "ASHB-11KV-008261,ASHB-11KV-014619").split(",")
CIM = os.environ.get("GRIDWRIGHT_STUDY_TEST_CIM_PAIR", "CIM9004-17.28KV-001140,CIM9083-17.28KV-011935").split(",")


def _has(codes: list[str]) -> bool:
    return all((PLATFORM / f"{c}.json").exists() for c in codes)


def _pair(small: dict, tie: bool = False) -> tuple[dict, dict, list]:
    """Two copies of the small feeder, 5 km apart, with the same ids; optionally a tie point both reach."""
    a = copy.deepcopy(small["network"])
    b = copy.deepcopy(small["network"])
    a["feeder_code"], b["feeder_code"] = "TEST-A", "TEST-B"
    for n in b["nodes"]:
        n["lonlat"] = [round(n["lonlat"][0] + 0.05, 7), n["lonlat"][1]]
    if tie:
        n1a = next(n["lonlat"] for n in a["nodes"] if n["id"] == "N1")
        p = [round(n1a[0] + 0.025, 7), n1a[1]]  # half way to B's N1
        a["nodes"].append({"id": "TIEPT", "lonlat": p, "label": "tie point"})
        b["nodes"].append({"id": "TIEPT", "lonlat": p, "label": "tie point"})
        a["sections"].append({"id": "S9", "from_node": "N1", "to_node": "TIEPT", "phase": "ABC", "vertices": []})
        a["devices"] += [
            {"id": "SW9", "type": "switch", "section_id": "S9", "location": "to", "equipment_id": "SW_400",
             "state": "open"},
            {"id": "C9", "type": "cable", "section_id": "S9", "location": "body", "equipment_id": "CBL_630",
             "length_m": 1200},
        ]  # fmt: skip
        b["sections"].append({"id": "S10", "from_node": "TIEPT", "to_node": "N1", "phase": "ABC", "vertices": []})
        b["devices"].append(
            {"id": "C10", "type": "cable", "section_id": "S10", "location": "body", "equipment_id": "CBL_630",
             "length_m": 1300}
        )  # fmt: skip
    return a, b, small["equipment"]


def _compile(network: dict, equipment: list, freq: float = 50.0):
    feeder = build_feeder(network, equipment)
    engine = Engine(export_feeder(feeder, freq))
    engine.compile()
    return feeder, engine


# ---------------------------------------------------------------------------------------------- ids
def test_colliding_ids_are_prefixed_and_mapped(small):
    a, b, eq = _pair(small)
    net, idm = merge([a, b], eq, None)
    ids = {n["id"] for n in net["nodes"]}
    assert len(net["nodes"]) == 1 + 2 * len(a["nodes"])
    assert {"N1", "TEST-B/N1", idm["bus"]} <= ids
    assert idm["renamed"]["TEST-B"]["node:N1"] == "node:TEST-B/N1"
    assert idm["renamed"]["TEST-B"]["section:S1"] == "section:TEST-B/S1"
    assert idm["renamed"]["TEST-B"]["breaker:CB1"] == "breaker:TEST-B/CB1"
    assert "TEST-A" not in idm["renamed"]  # the first feeder keeps every platform id
    assert original_id("node:TEST-B/N1", idm) == ("TEST-B", "node:N1")
    assert original_id("section:S1", idm) == ("TEST-A", "section:S1")
    # every reference points at the renamed element of its own feeder
    secs = {s["id"]: s for s in net["sections"]}
    assert (secs["TEST-B/S1"]["from_node"], secs["TEST-B/S1"]["to_node"]) == ("TEST-B/SRC", "TEST-B/N1")
    devs = {(d["type"], d["id"]): d for d in net["devices"]}
    assert devs[("cable", "TEST-B/C1")]["section_id"] == "TEST-B/S1"
    assert {ld["device_id"] for ld in net["loads"]} >= {"LD3", "TEST-B/LD3"}
    assert len({ld["customer_id"] for ld in net["loads"]}) == 2 * len(a["loads"])
    # feeder_of, links, one source
    fo = idm["feeder_of"]
    assert fo["node:N2L"] == "TEST-A" and fo["node:TEST-B/N2L"] == "TEST-B"
    assert fo["section:TEST-B/S3"] == "TEST-B" and fo["transformer:TEST-B/T3"] == "TEST-B"
    assert fo[f"node:{idm['bus']}"] == SUBSTATION_KEY
    assert set(idm["links"]) == {"TEST-A", "TEST-B"}
    assert net["head_node_id"] == idm["bus"] == net["source"]["node_id"]
    assert idm["ties"] == {}
    fields = {(x["element"], x["field"]) for x in idm["assumptions"]}
    assert ("source", "substation_source") in fields and ("source:TEST-B", "dropped") in fields


def test_same_node_without_coordinates_merges_only_on_a_shared_section():
    def net(code: str, extra: str) -> dict:
        return {
            "feeder_code": code,
            "head_node_id": f"H{code}",
            "source": {"id": "s", "node_id": f"H{code}", "kvll": 11.0},
            "nodes": [{"id": f"H{code}"}, {"id": "X"}, {"id": "Y"}],
            "sections": [
                {"id": f"S{code}", "from_node": f"H{code}", "to_node": "X"},
                {"id": "CAB", "from_node": "X", "to_node": "Y"},  # the same cabinet link in both exports
                {"id": extra, "from_node": "Y", "to_node": "Z"},
            ],
            "devices": [],
            "loads": [],
        }

    a, b = net("A", "EA"), net("B", "EB")
    b["sections"][1] = {"id": "CAB", "from_node": "Y", "to_node": "X"}  # drawn the other way round
    merged, idm = merge([a, b], [], None)
    ids = {n["id"] for n in merged["nodes"]}
    assert {"X", "Y"} <= ids and "B/X" not in ids
    assert sum(1 for s in merged["sections"] if s["id"] == "CAB") == 1
    assert idm["shared"]["section:CAB"] == ["A", "B"]
    assert "Z" in ids and "B/Z" in ids  # leaf only reached by different sections: two different nodes


# ---------------------------------------------------------------------------------------------- solve
def test_merged_pair_solves_and_balances(small):
    a, b, eq = _pair(small)
    _, alone = _compile(a, eq)
    one = alone.solve(1.0).metrics()
    net, idm = merge([a, b], eq, None)
    _, engine = _compile(net, idm["equipment"])
    snap = engine.solve(1.0)
    m = snap.metrics()
    assert m["converged"] and m["dead_nodes"] == 0
    assert m["source_kw"] == pytest.approx(m["load_kw"] + m["losses_kw"], rel=1e-4, abs=0.05)
    assert m["load_kw"] == pytest.approx(2 * one["load_kw"], rel=1e-3)
    figs = feeder_figures(engine, snap, idm["feeder_of"])
    for code in ("TEST-A", "TEST-B"):
        assert figs[code]["load_kw"] == pytest.approx(one["load_kw"], rel=1e-3)
        assert figs[code]["losses_kw"] == pytest.approx(one["losses_kw"], rel=0.05)
        assert figs[code]["min_voltage_pu"] <= one["min_voltage_pu"] + 1e-6  # the source carries both now
    assert figs["TEST-A"]["losses_kw"] + figs["TEST-B"]["losses_kw"] == pytest.approx(m["losses_kw"], rel=0.01)


def test_substation_fault_level_and_transformer(small):
    a, b, eq = _pair(small)
    net, _ = merge([a, b], eq, {"name": "SUB X", "mva_sc": 250, "x_r": 10})
    z = net["source"]["impedance"]
    assert math.hypot(z["r1"], z["x1"]) == pytest.approx(11.0**2 / 250, rel=1e-4)
    assert z["x1"] / z["r1"] == pytest.approx(10, rel=1e-3)
    assert net["head_node_id"] == "SUB X"

    tx = {"kva": 20000, "z_pct": 10, "hv_kv": 66}
    net, idm = merge([a, b], eq, {"name": "SUB X", "mva_sc": 1500, "transformer": tx})
    z = net["source"]["impedance"]
    zt = 0.10 * 121 / 20  # ohm at 11 kV
    assert math.hypot(z["r0"], z["x0"]) == pytest.approx(zt, rel=1e-4)  # Dyn: the delta blocks the grid's Z0
    assert z["x1"] > z["x0"]

    net, idm = merge([a, b], eq, {"name": "SUB X", "mva_sc": 1500, "transformer": {**tx, "as_element": True}})
    assert net["source"]["kvll"] == 66
    assert idm["feeder_of"]["transformer:SUB X-TX"] == SUBSTATION_KEY
    _, engine = _compile(net, idm["equipment"])
    snap = engine.solve(1.0)
    m = snap.metrics()
    assert m["converged"] and m["dead_nodes"] == 0
    assert m["source_kw"] == pytest.approx(m["load_kw"] + m["losses_kw"], rel=1e-4, abs=0.05)
    assert 0.9 < snap.node_vmin_pu["SUB X"] < 1.0  # the drop across the transformer, no tap changer
    figs = feeder_figures(engine, snap, idm["feeder_of"])
    assert figs[SUBSTATION_KEY]["max_transformer_loading_pct"] > 0


# ---------------------------------------------------------------------------------------------- ties
def test_tie_between_feeders_restores_load_in_contingency(small):
    a, b, eq = _pair(small, tie=True)
    net, idm = merge([a, b], eq, None)
    assert idm["shared"]["node:TIEPT"] == ["TEST-A", "TEST-B"]
    assert idm["ties"]["SW9"]["feeders"] == ["TEST-A", "TEST-B"]
    feeder, engine = _compile(net, idm["equipment"])
    part = contingency.run(feeder, engine, {}, get_settings().limits(), node_load_kw(engine))
    rows = {r["section"]: r for r in part["details"]["contingencies"]}
    for head in ("S1", "TEST-B/S1"):  # trip either feeder's breaker: the other one picks it up through SW9
        r = rows[head]
        assert r["lost_kw"] > 400
        assert r["tie"] == "SW9"
        assert r["restored_kw"] == pytest.approx(r["lost_kw"], abs=0.5)
    result = {"violations": part["violations"], "details": {"contingency_n1": part["details"]}}
    by = split_result(result, idm["feeder_of"], None, idm["ties"])
    back = {x["outage"]: x for x in by["TEST-A"]["backfed_by"]}
    assert back["S1"]["from_feeder"] == "TEST-B"
    assert {x["from_feeder"] for x in by["TEST-B"]["backfed_by"]} == {"TEST-A"}


def test_split_result_counts_violations_per_feeder():
    fo = {"node:N1": "A", "section:S1": "A", "node:B/N1": "B", "transformer:T": "B", "node:SUB": SUBSTATION_KEY}
    result = {
        "violations": [
            {"rule_id": "STUDY-PF-001", "element_ids": ["node:N1"]},
            {"rule_id": "STUDY-PF-001", "element_ids": ["node:B/N1"]},
            {"rule_id": "STUDY-PF-004", "element_ids": ["transformer:T"]},
            {"rule_id": "STUDY-PF-005", "element_ids": []},
        ]
    }
    by = split_result(result, fo, {"A": {"min_voltage_pu": 0.93}})
    assert by["A"]["violations"] == 1 and by["A"]["min_voltage_pu"] == 0.93
    assert by["B"]["violations_by_rule"] == {"STUDY-PF-001": 1, "STUDY-PF-004": 1}
    assert by[SUBSTATION_KEY]["violations"] == 0


# ---------------------------------------------------------------------------------------------- real feeders
def _load(codes: list[str]) -> list[dict]:
    return [json.loads((PLATFORM / f"{c}.json").read_text(encoding="utf-8")) for c in codes]


@pytest.mark.skipif(not _has(ASHB), reason="no exported Ashbourne feeders in var/platform")
def test_ashbourne_pair():
    data = _load(ASHB)
    alone = []
    for d in data:
        _, e = _compile(d["network"], d["equipment"])
        alone.append(e.solve(1.0).metrics())
    net, idm = merge([d["network"] for d in data], [d["equipment"] for d in data], {"name": "ASHBOURNE"})
    assert len(net["nodes"]) == 1 + sum(len(d["network"]["nodes"]) for d in data)
    assert idm["renamed"] == {} and idm["shared"] == {} and idm["ties"] == {}
    feeder, engine = _compile(net, idm["equipment"])
    snap = engine.solve(1.0)
    m = snap.metrics()
    assert m["converged"] and m["dead_nodes"] == 0
    assert m["source_kw"] == pytest.approx(m["load_kw"] + m["losses_kw"], rel=1e-3, abs=0.5)
    assert m["load_kw"] == pytest.approx(sum(x["load_kw"] for x in alone), rel=1e-3, abs=0.5)
    figs = feeder_figures(engine, snap, idm["feeder_of"])
    for d, one in zip(data, alone, strict=True):
        assert figs[d["network"]["feeder_code"]]["load_kw"] == pytest.approx(one["load_kw"], rel=1e-3, abs=0.5)
    part = contingency.run(feeder, engine, {}, get_settings().limits(), node_load_kw(engine))
    assert part["summary"]["contingencies"] > 0
    assert part["summary"]["restorable"] == 0  # no tie between the two in the data


@pytest.mark.skipif(not _has(CIM), reason="no exported CIM feeders in var/platform")
def test_cim_pair_shares_a_switch_cabinet_and_backfeeds():
    data = _load(CIM)
    net, idm = merge([d["network"] for d in data], [d["equipment"] for d in data], None)
    assert idm["renamed"] == {}  # the shared cabinet GS5788 is one set of elements, not a collision
    assert "node:18186221" in idm["shared"]
    assert idm["ties"]["5436424:GS5788-4"]["feeders"] == CIM
    feeder, engine = _compile(net, idm["equipment"], 60.0)
    head = data[1]["network"]["head_node_id"]  # trip CIM9083 at its head
    outage = next(
        s["id"]
        for s in net["sections"]
        if head in (s["from_node"], s["to_node"])
        and not s["id"].startswith("LINK-")
        and any(d["section_id"] == s["id"] and d["type"] in ("breaker", "switch") for d in net["devices"])
    )
    part = contingency.run(feeder, engine, {"elements": [outage]}, get_settings().limits(), node_load_kw(engine))
    r = part["details"]["contingencies"][0]
    assert r["lost_kw"] > 1000
    assert r["tie"] == "5436424:GS5788-4"
    assert r["restored_kw"] == pytest.approx(r["lost_kw"], abs=1.0)


def test_runner_takes_several_networks(small):
    """A request with ``networks`` is merged by the runner; results are split per feeder and validate."""
    import copy

    from gridwright_study.model import StudyRequest
    from gridwright_study.studies import run as run_study

    b = copy.deepcopy(small["network"])
    b["feeder_code"] = "TEST-B"
    for n in b["nodes"]:  # a different place: same ids, different elements
        if n.get("lonlat"):
            n["lonlat"] = [n["lonlat"][0] + 0.05, n["lonlat"][1]]
    r = run_study(StudyRequest(networks=[small["network"], b], equipment=small["equipment"],
                               substation={"id": "SUB-T", "name": "Test substation"}, study_type="powerflow"),
                  "mf1").result  # fmt: skip
    assert set(r["by_feeder"]) >= {small["network"]["feeder_code"], "TEST-B"}
    assert r["feeders"] and r["merge"]["bus"]
    one = run_study(StudyRequest(network=small["network"], equipment=small["equipment"], study_type="powerflow"),
                    "mf2").result["summary"]  # fmt: skip
    assert r["summary"]["load_kw"] == pytest.approx(2 * one["load_kw"], rel=1e-3)
    with pytest.raises(ValueError, match="network"):
        StudyRequest(network=small["network"], networks=[b], study_type="powerflow")
