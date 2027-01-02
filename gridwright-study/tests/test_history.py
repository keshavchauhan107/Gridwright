"""What a stored result says about itself, runs kept as history, and running an earlier study again."""

from __future__ import annotations

import copy
import json
import sqlite3
from contextlib import closing
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from contract_checks import errors, validator
from gridwright_study import __version__
from gridwright_study.api import create_app
from gridwright_study.config import get_settings
from gridwright_study.results import ResultStore

LOAD_20 = {"name": "20 % more load", "edits": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}]}


@pytest.fixture
def client():
    with TestClient(create_app(get_settings(), inline=True)) as c:
        yield c


def edited(small: dict) -> dict:
    after = copy.deepcopy(small)
    after["network"]["loads"][0]["kva"] += 50
    return after


def test_a_result_says_what_produced_it(client, small):
    res = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"}).json()
    stored = client.get(f"/studies/{res['study_id']}").json()
    assert stored == res
    assert errors(validator("study-result.schema.json"), stored) == []
    created, finished = (datetime.fromisoformat(stored[k]) for k in ("created", "finished"))
    assert created.tzinfo and created <= finished
    assert stored["service_version"] == __version__ and stored["engine"]["version"]
    assert "rerun_of" not in stored

    row = client.get("/studies").json()[0]
    assert {k: row[k] for k in ("input_revision", "created", "finished", "service_version")} == {
        k: stored[k] for k in ("input_revision", "created", "finished", "service_version")
    }
    assert row["engine_version"] == stored["engine"]["version"] and row["rerun_of"] is None


def test_revision_of_a_network_without_running_anything(client, small):
    res = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"}).json()
    assert client.post("/revision", json=small).json() == {"input_revision": res["input_revision"]}
    small["network"]["devices"].reverse()  # a device removed and put back by an undo comes last: the same network
    small["equipment"].reverse()
    assert client.post("/revision", json=small).json() == {"input_revision": res["input_revision"]}
    assert client.post("/revision", json=edited(small)).json()["input_revision"] != res["input_revision"]
    assert client.post("/revision", json={"equipment": []}).status_code == 422
    assert len(client.get("/studies").json()) == 1


def test_running_again_on_the_edited_network_keeps_the_old_run(client, small):
    body = {**small, "request_id": "once", "scenario": LOAD_20, "studies": ["powerflow"], "limits": {"vmin_pu": 0.97}}
    old = client.post("/what-if?wait=60", json=body).json()
    after = edited(small)
    new = client.post(f"/studies/{old['study_id']}/rerun?wait=60", json=after).json()
    assert new["status"] == "done" and new["study_id"] != old["study_id"]
    assert new["rerun_of"] == old["study_id"]
    assert new["input_revision"] == client.post("/revision", json=after).json()["input_revision"]
    # the same question: scenario, studies and limits
    assert [new[k] for k in ("scenario_name", "study_types")] == [old[k] for k in ("scenario_name", "study_types")]
    assert new["limits"] == old["limits"]
    assert new["summary"]["load_kw"] > old["summary"]["load_kw"]
    assert errors(validator("study-result.schema.json"), new) == []
    # the old run is unchanged and both are listed, newest first
    assert client.get(f"/studies/{old['study_id']}").json() == old
    rows = client.get("/studies").json()
    assert [r["study_id"] for r in rows] == [new["study_id"], old["study_id"]]
    assert rows[0]["rerun_of"] == old["study_id"] and rows[0]["scenario_name"] == "20 % more load"


def test_running_again_without_a_network_repeats_the_same_inputs(client, small):
    old = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"}).json()
    new = client.post(f"/studies/{old['study_id']}/rerun?wait=60").json()
    assert new["study_id"] != old["study_id"] and new["input_revision"] == old["input_revision"]
    assert new["summary"] == old["summary"]


def test_a_rerun_takes_a_network_and_nothing_else(client, small):
    old = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"}).json()
    r = client.post(f"/studies/{old['study_id']}/rerun", json={**small, "study_type": "load_growth"})
    assert r.status_code == 422 and "study_type" in r.json()["message"]
    assert client.post("/studies/st_nope/rerun", json=small).status_code == 404


def test_a_rerun_on_a_network_without_the_element_says_so(client, small):
    edit = {"op": "add_der", "kind": "pv", "kw": 100, "at": {"node": "N2"}}
    old = client.post("/what-if?wait=60", json={**small, "scenario": {"edits": [edit]}}).json()
    gone = json.loads(json.dumps(small).replace('"N2"', '"N2b"'))
    new = client.post(f"/studies/{old['study_id']}/rerun?wait=60", json=gone).json()
    assert new["status"] == "failed" and new["error_code"] == "unknown_id"
    assert new["rerun_of"] == old["study_id"] and new["created"]
    assert client.get(f"/studies/{old['study_id']}").json() == old


def test_a_service_of_version_0_1_can_share_the_store(client, small):
    """Its results get a revision when they are asked for, and it can still add its own: study_run is as it left it."""
    res = client.post("/studies?wait=60", json={**small, "study_type": "powerflow"}).json()
    root = get_settings().results_dir
    path = root / res["study_id"] / "result.json"
    old = {k: v for k, v in res.items() if k not in ("input_revision", "created", "finished", "service_version")}
    path.write_text(json.dumps(old), encoding="utf-8")
    with closing(sqlite3.connect(root / "index.sqlite")) as db, db:
        db.execute("drop table study_origin")

    store = ResultStore(root)
    opened = store.result(res["study_id"])
    row = store.list()[0]
    assert ResultStore(root).list() == store.list() == [row]
    assert row["input_revision"] == res["input_revision"] and row["engine_version"] == res["engine"]["version"]
    assert row["service_version"] is None
    assert opened == {
        **old,
        "input_revision": res["input_revision"],
        "created": row["created"],
        "finished": row["finished"],
    }
    assert json.loads(path.read_text(encoding="utf-8")) == old  # read, not rewritten

    with closing(sqlite3.connect(root / "index.sqlite")) as db, db:
        db.execute("delete from study_origin")
    assert store.list() == [row]  # the same when the list comes first

    with closing(sqlite3.connect(root / "index.sqlite")) as db, db:  # how 0.1.0 adds a run
        values = ("st_later", "F", "powerflow", "queued", 1.0, None, None, None)
        db.execute("insert into study_run values (?,?,?,?,?,?,?,?)", values)
    assert [r["study_id"] for r in ResultStore(root).list()] == [res["study_id"], "st_later"]
    store.delete(res["study_id"])
    assert [r["study_id"] for r in store.list()] == ["st_later"]


def test_running_again_keeps_the_equipment_the_scenario_borrowed(client, small):
    """A scenario may name a library conductor the feeder does not use. The platform then sends today's network with
    the equipment in use only, so the rerun takes the borrowed item from the earlier request."""
    used = next(e for e in small["equipment"] if e["type"] == "overhead_line")
    big = {**copy.deepcopy(used), "id": "OH_BIG", "rated_current_a": 900}
    edit = {"op": "replace_conductor", "target": {"section": "S2"}, "equipment_id": "OH_BIG"}
    body = {**small, "equipment": [*small["equipment"], big], "scenario": {"edits": [edit]}}
    old = client.post("/what-if?wait=60", json=body).json()
    assert old["status"] == "done", old

    after = edited(small)
    new = client.post(f"/studies/{old['study_id']}/rerun?wait=60", json=after).json()
    assert new["status"] == "done", new
    assert new["input_revision"] == client.post("/revision", json=after).json()["input_revision"]

    todays = {**after, "equipment": [*after["equipment"], {**big, "rated_current_a": 950}]}
    again = client.post(f"/studies/{old['study_id']}/rerun?wait=60", json=todays).json()
    sent = ResultStore(get_settings().results_dir).request(again["study_id"])["equipment"]
    assert [e["rated_current_a"] for e in sent if e["id"] == "OH_BIG"] == [
        950
    ]  # today's item wins over the earlier one
