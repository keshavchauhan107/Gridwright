"""The results table: rows agree with the solve, and questions about them get the right rows."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gridwright_study.api import create_app
from gridwright_study.config import Settings
from gridwright_study.core.tables import COLUMNS, KINDS, query
from gridwright_study.errors import InvalidRequest, NotFound
from gridwright_study.model import StudyRequest
from gridwright_study.results import ResultStore
from gridwright_study.studies import run
from test_phase8_multi import _pair


def solve(small: dict, **body):
    return run(StudyRequest(network=small["network"], equipment=small["equipment"], **body), "st_test")


@pytest.fixture
def plain(small):
    return solve(small, study_type="powerflow")


@pytest.fixture
def grown(small):
    edit = {"op": "scale_load", "target": {"node": "N2L"}, "factor": 1.4}
    return solve(small, scenario={"edits": [edit]})


def rows(out, kind: str, **how) -> list[dict]:
    return query(out.tables[f"{kind}@1"], top=200, **how)["rows"]


def test_every_kind_is_stored_for_every_level(small):
    out = solve(small, study_type="powerflow", options={"load_levels": [1.0, 0.5]})
    assert set(out.tables) == {f"{k}@{lv}" for k in KINDS for lv in ("1", "0.5")}
    assert out.result["tables"] == {"kinds": list(KINDS), "levels": [1.0, 0.5], "href": "/studies/st_test/elements"}
    for doc in out.tables.values():
        assert doc["columns"] == list(COLUMNS[doc["kind"]])
        assert all(len(r) == len(doc["columns"]) for r in doc["base"])


def test_rows_add_up_to_the_summary(small, plain):
    s = plain.result["summary"]
    assert sum(r["losses_kw"] for r in rows(plain, "sections")) == pytest.approx(s["losses_kw"], abs=0.01)
    assert sum(r["losses_kw"] for r in rows(plain, "laterals")) == pytest.approx(s["losses_kw"], abs=0.01)
    assert sum(r["kw"] for r in rows(plain, "loads")) == pytest.approx(s["load_kw"], abs=0.01)
    assert sum(r["load_kw"] for r in rows(plain, "laterals")) == pytest.approx(s["load_kw"], abs=0.1)
    assert rows(plain, "nodes")[0]["id"] == s["min_voltage_node"]
    assert rows(plain, "nodes")[0]["v_min_pu"] == s["min_voltage_pu"]
    assert rows(plain, "sections")[0]["id"] == s["max_line_loading_section"]
    assert rows(plain, "transformers")[0]["loading_pct"] == s["max_transformer_loading_pct"]
    head = next(r for r in rows(plain, "sections") if r["id"] == "S1")
    assert head["kw"] == pytest.approx(s["source_kw"], abs=0.01) and head["pf"] == s["source_pf"]


def test_ids_exist_in_the_network(small, plain):
    net = small["network"]
    sections, nodes = {s["id"] for s in net["sections"]}, {n["id"] for n in net["nodes"]}
    devices = {f"{d['type']}:{d['id']}" for d in net["devices"]}
    assert {r["id"] for r in rows(plain, "sections")} == sections
    assert {r["id"] for r in rows(plain, "nodes")} == nodes
    for kind in ("transformers", "devices", "loads"):
        assert {r["id"] for r in rows(plain, kind)} <= devices
    assert {r["id"] for r in rows(plain, "laterals")} <= sections | {"main"}


def test_laterals_of_the_small_feeder(plain):
    found = {r["id"]: r for r in rows(plain, "laterals")}
    assert set(found) == {"main", "S2", "S7"}
    assert found["main"]["type"] == "main" and found["S2"]["type"] == "lateral"
    assert found["S2"]["from_node"] == "N1" and found["S2"]["worst_node"] == "N3L"
    assert {r["id"] for r in rows(plain, "sections", where={"lateral": "S2"})} == {"S2", "S3", "S4", "S5"}


def test_open_switch_and_dead_part(plain):
    sw = next(r for r in rows(plain, "devices") if r["id"] == "switch:SW7")
    assert sw["state"] == "open" and sw["current_a"] == 0
    dead = [r for r in rows(plain, "nodes") if not r["supplied"]]
    assert {r["id"] for r in dead} == {"N5", "N6"} and "v_min_pu" in dead[0] and dead[0]["v_min_pu"] is None
    assert [r["id"] for r in rows(plain, "nodes")][-2:] == ["N5", "N6"]  # without a value: last, not "lowest"


def test_query_ranks_limits_and_counts(plain):
    doc = plain.tables["transformers@1"]
    top = query(doc, top=1)
    assert top["matched"] == top["total"] == 2 and [r["id"] for r in top["rows"]] == ["transformer:T5"]
    assert query(doc, at_least=80)["matched"] == 1
    assert query(doc, sort="spare_kva")["rows"][0]["id"] == "transformer:T5"  # least room first
    assert query(doc, sort="rating_kva", order="asc")["rows"][0]["rating_kva"] == 25
    assert query(doc)["totals"]["rating_kva"] == 275
    stats = query(doc)["stats"]
    assert stats["min"] < stats["mean"] < stats["max"] == top["rows"][0]["loading_pct"]


def test_query_by_name(plain):
    doc = plain.tables["nodes@1"]
    got = query(doc, ids=["node:N4", "n2l", "Node N3", "NOPE"])
    assert {r["id"] for r in got["rows"]} == {"N4", "N2L", "N3"} and got["not_found"] == ["NOPE"]
    assert query(plain.tables["transformers@1"], ids=["T3"])["rows"][0]["id"] == "transformer:T3"
    assert query(plain.tables["loads@1"], where={"consumer_class": "industrial"})["matched"] == 1


def test_change_compares_scenario_with_base(grown):
    got = query(grown.tables["transformers@1"], case="change")
    first = got["rows"][0]
    assert first["id"] == "transformer:T3" and first["change"] > 20
    assert first["loading_pct"] - first["before"] == pytest.approx(first["change"], abs=0.01)
    assert query(grown.tables["transformers@1"])["case"] == "scenario"
    assert query(grown.tables["transformers@1"], case="base")["rows"][0]["id"] == "transformer:T5"
    # more load: the voltage falls, and the largest change comes first whatever its sign
    fell = query(grown.tables["nodes@1"], case="change", sort="v_min_pu")["rows"][0]
    assert fell["id"] == "N2L" and fell["change"] < 0
    s2 = {c: next(r for r in rows(grown, "sections", case=c) if r["id"] == "S2") for c in ("base", "scenario")}
    assert s2["scenario"]["load_below_kw"] - s2["base"]["load_below_kw"] == pytest.approx(135 * 0.4, abs=0.1)


@pytest.mark.parametrize(
    "how", [{"sort": "nope"}, {"order": "up"}, {"case": "scenario"}, {"case": "change"}, {"where": {"x": 1}}]
)
def test_questions_the_table_cannot_answer(plain, how):
    with pytest.raises(InvalidRequest):
        query(plain.tables["nodes@1"], **how)


def test_new_connection_line_is_in_the_table(small):
    lon, lat = next(n["lonlat"] for n in small["network"]["nodes"] if n["id"] == "N4")
    edit = {"op": "add_load", "at": {"place": {"lonlat": [lon + 0.03, lat], "label": "Farm"}}, "kva": 300}
    out = solve(small, scenario={"edits": [edit]})
    end = query(out.tables["nodes@1"], ids=["Farm"])["rows"][0]
    line = query(out.tables["sections@1"], ids=["scenario:0"])["rows"][0]
    at = out.result["resolved"][0]["connection"]
    assert end["v_min_pu"] == at["by_level"]["1"]["voltage_pu"] and line["length_m"] == at["length_m"]
    assert query(out.tables["nodes@1"], ids=["Farm"], case="base")["not_found"] == ["Farm"]
    new = query(out.tables["loads@1"], ids=["scenario:0"])["rows"][0]
    assert new["kva"] == pytest.approx(300, rel=0.01) and new["pf"] == pytest.approx(0.9, abs=1e-3)


def test_several_feeders_keep_their_own_main_line(small):
    first, second, equipment = _pair(small)
    out = run(StudyRequest(networks=[first, second], equipment=equipment, study_type="powerflow"), "st_t")
    codes = {first["feeder_code"], second["feeder_code"]}
    mains = [r for r in rows(out, "laterals") if r["type"] == "main"]
    assert {r["id"] for r in mains} == {f"main:{c}" for c in codes} and {r["feeder"] for r in mains} == codes
    assert all(r["load_kw"] > 300 for r in mains)
    synthetic = {s.split(":", 1)[1] for s in out.result["merge"]["synthetic"]}
    assert synthetic and not synthetic & {r["id"] for k in KINDS for r in rows(out, k)}
    assert {r["feeder"] for r in rows(out, "nodes")} == codes
    total = sum(r["losses_kw"] for r in rows(out, "sections"))
    assert total == pytest.approx(out.result["summary"]["losses_kw"], abs=0.05)


def test_stored_and_read_over_http(small, tmp_path):
    with TestClient(create_app(Settings(results_dir=tmp_path / "r"), inline=True)) as client:
        edit = {"op": "scale_load", "target": {"feeder": True}, "factor": 1.3}
        r = client.post("/what-if?wait=60", json={**small, "scenario": {"edits": [edit]}}).json()
        url = f"/studies/{r['study_id']}/elements"
        got = client.get(url, params={"kind": "transformers", "at_least": 100}).json()
        assert got["study_id"] == r["study_id"] and got["case"] == "scenario"
        assert [x["id"] for x in got["rows"]] == ["transformer:T5"]
        got = client.get(url, params={"kind": "nodes", "ids": "N4,N2L", "where": ["supplied:true"]}).json()
        assert got["matched"] == 2
        assert client.get(url, params={"kind": "poles"}).status_code == 422
        assert client.get(url, params={"level": 0.3}).status_code == 404
        assert client.get("/studies/st_none/elements").status_code == 404
        assert "sections" in client.get("/catalogue").json()["tables"]


def test_study_stored_without_tables(tmp_path):
    store = ResultStore(tmp_path / "r")
    store.create("st_old", {}, "F", ["powerflow"])
    store.save("st_old", {"status": "done", "levels": [1.0]}, {}, {})
    with pytest.raises(NotFound, match="Run the study again"):
        store.elements("st_old", "nodes")


def test_a_limit_nobody_breaks_still_tells_how_close_it_is(plain):
    found = query(plain.tables["transformers@1"], at_least=1000)
    assert found["matched"] == 0 and found["rows"] == []
    assert found["range"]["max"] == plain.result["summary"]["max_transformer_loading_pct"]
    assert "range" not in query(plain.tables["transformers@1"])


def test_charging_current_has_no_power_factor(small):
    """A branch without load carries only the charging current of its line: it must not rank as the worst."""
    for item in small["equipment"]:
        if item["type"] == "overhead_line":
            item["params"]["b1_us_per_km"] = 100.0
    lone = {"op": "set_switch", "device": "SW7", "state": "closed"}
    off = {"op": "scale_load", "target": {"zone": {"downstream_of": "SW7"}}, "factor": 0.0001}
    out = solve(small, scenario={"edits": [lone, off]})
    row = rows(out, "sections", ids=["S8"])[0]
    assert abs(row["kw"]) < 0.05 < abs(row["kvar"]) and "pf" not in row
    assert rows(out, "sections", sort="pf")[0]["id"] != "S8"


def test_the_page_lists_every_column():
    page = (Path(__file__).resolve().parents[1] / "docs" / "results-table.md").read_text(encoding="utf-8")
    for kind, columns in COLUMNS.items():
        part = page.split(f"### `{kind}`")[1].split("###")[0]
        assert [c for c in columns if f"| `{c}` |" not in part] == [], kind
