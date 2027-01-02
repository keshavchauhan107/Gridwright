"""What-if settings that used to be dropped in silence, places away from the network, and defaults that were not
reported."""

from __future__ import annotations

import pytest

from contract_checks import errors, validator
from gridwright_study.core.revision import input_revision
from gridwright_study.digest import digest
from gridwright_study.errors import InvalidRequest, NotFound, PlaceUnresolved, UnknownId
from gridwright_study.jobs import Jobs
from gridwright_study.model import StudyRequest
from gridwright_study.platform import scenario_equipment
from gridwright_study.results import ResultStore
from gridwright_study.studies import run

KM = 1 / 111.2  # degrees of latitude in a km


def what_if(small: dict, edits: list[dict], **body):
    scenario = {"edits": edits, **{k: body.pop(k) for k in ("load_levels", "sweep") if k in body}}
    return run(
        StudyRequest(network=small["network"], equipment=small["equipment"], scenario=scenario, **body), "st_test"
    )


def place(small: dict, nid: str, km: float) -> dict:
    lon, lat = next(n["lonlat"] for n in small["network"]["nodes"] if n["id"] == nid)
    return {"place": {"lonlat": [lon, lat - km * KM], "label": "Farm"}}


def assumed(result: dict, element: str = "scenario:0") -> dict:
    return {a["field"]: a for a in result["assumptions"] if a["element"] == element}


def test_results_still_fit_the_contract(small):
    edits = [
        {"op": "add_load", "at": place(small, "N4", 3), "kva": 400},
        {"op": "add_capacitor", "at": {"node": "N4"}, "kvar": 300, "switched": {"on_pu": 0.98}},
        {"op": "set_source", "pu": 1.01, "kvll": 11},
    ]
    sweep = {"edit": 0, "field": "kva", "values": [100, 400]}
    out = what_if(small, edits, sweep=sweep)
    assert not errors(validator("study-result.schema.json"), out.result)
    request = {"network": small["network"], "equipment": small["equipment"], "studies": ["powerflow"]}
    request["scenario"] = {"edits": edits, "sweep": sweep}
    assert not errors(validator("study-request.schema.json"), request)
    nodes = {f"node:{n['id']}" for n in small["network"]["nodes"]}
    for ov in out.overlays.values():  # the new line and its end are not on the map
        assert {v["id"] for v in ov["values"] if v["id"].startswith("node:")} <= nodes


# ---------------------------------------------------------------------------------------------- default values
def test_a_load_without_power_factor_reports_the_default(small):
    edit = {"op": "add_load", "at": {"node": "N4"}, "kva": 100}
    found = assumed(what_if(small, [edit]).result)
    assert found["pf"]["value"] == 0.9 and found["pf"]["source"].endswith("#load.pf")
    assert "pf" not in assumed(what_if(small, [{**edit, "pf": 0.95}]).result)


def test_der_defaults_are_reported(small):
    at = {"node": "N4"}
    pv = assumed(what_if(small, [{"op": "add_der", "kind": "pv", "at": at, "kw": 100}]).result)
    assert pv["inverter_kva"]["value"] == pytest.approx(110) and pv["pf"]["value"] == 1.0
    bess = assumed(what_if(small, [{"op": "add_der", "kind": "bess", "at": at, "kw": 100}]).result)
    assert bess["kwh"]["value"] == 200


def test_defaults_are_reported_when_the_circuit_is_rebuilt(small):
    edits = [
        {"op": "set_phase", "section": "S4", "phases": "A"},
        {"op": "add_load", "at": {"node": "N4"}, "kva": 100},
    ]
    assert assumed(what_if(small, edits).result, "scenario:1")["pf"]["value"] == 0.9


def test_transformer_without_impedance_uses_and_reports_a_default(small):
    small["equipment"].append({"type": "transformer", "id": "TX_NEW", "rated_kva": 630, "params": {}})
    r = what_if(small, [{"op": "replace_transformer", "device": "T3", "equipment_id": "TX_NEW"}]).result
    assert assumed(r, "equipment:TX_NEW")["z1_pct"]["value"] == 5.0
    assert r["delta"]["max_transformer_loading_pct"] <= 0


# ---------------------------------------------------------------------------------------------- places
def test_a_far_place_gets_a_line(small):
    near = what_if(small, [{"op": "add_load", "at": place(small, "N4", 0.05), "kva": 500, "pf": 0.9}]).result
    far = what_if(small, [{"op": "add_load", "at": place(small, "N4", 8), "kva": 500, "pf": 0.9}]).result
    assert "connection" not in near["resolved"][0]
    line = far["resolved"][0]["connection"]
    assert line["length_m"] == pytest.approx(8000, rel=0.03)
    assert far["resolved"][0]["distance_m"] == line["length_m"]
    assert "new 8." in far["resolved"][0]["summary"] or "new 7.9" in far["resolved"][0]["summary"]
    assert assumed(far)["connection_line_m"]["value"] == line["length_m"]
    # the line's losses are in the total, and its end is below the node it starts from
    extra = far["scenario"]["losses_kw"] - near["scenario"]["losses_kw"]
    assert extra == pytest.approx(line["by_level"]["1"]["losses_kw"], rel=0.15) and extra > 1
    assert line["by_level"]["1"]["voltage_pu"] < far["scenario"]["min_voltage_pu"] + 0.02


def test_limits_are_checked_at_the_end_of_the_new_line(small):
    r = what_if(small, [{"op": "add_load", "at": place(small, "N4", 15), "kva": 3000, "pf": 0.85}]).result
    found = [f for f in r["violations_new"] if f.get("place") == "Farm"]
    assert [f["rule_id"] for f in found] == ["STUDY-PF-001"]
    assert found[0]["element_ids"] == ["node:N4"] and "km line from N4" in found[0]["message"]


def test_a_place_beyond_reach_is_refused(small):
    with pytest.raises(PlaceUnresolved, match=r"Farm is 4\d\.\d km from the nearest point"):
        what_if(small, [{"op": "add_load", "at": place(small, "N4", 44), "kva": 500}])


def test_a_small_far_load_is_not_hung_on_a_low_voltage_node(small):
    at = place(small, "N3L", -2)  # north of N3L, the low-voltage side of T5
    assert what_if(small, [{"op": "add_load", "at": at, "kva": 20}]).result["resolved"][0]["nodes"] == ["N3"]
    at["level"] = "lv"  # unless asked for
    assert what_if(small, [{"op": "add_load", "at": at, "kva": 20}]).result["resolved"][0]["nodes"] == ["N3L"]


def test_pv_export_limit_counts_the_end_of_the_line(small):
    edit = {"op": "add_der", "kind": "pv", "at": place(small, "N4", 12), "kw": 4000}
    r = what_if(small, [edit], limits={"vmax_pu": 1.02}).result
    assert any(f["rule_id"] == "STUDY-PF-002" and f.get("place") == "Farm" for f in r["violations_new"])
    cap = next(x for x in r["recommendations"] if "Limit PV export" in x["title"])
    again = what_if(small, cap["scenario"]["edits"], limits={"vmax_pu": 1.02}).result
    assert not [f for f in again["violations_new"] if f["rule_id"] == "STUDY-PF-002"]
    assert again["resolved"][0]["connection"]["by_level"]["0.1"]["voltage_pu"] <= 1.02


# ---------------------------------------------------------------------------------------------- settings
def test_switched_capacitor_follows_its_voltage(small):
    def solve(**extra):
        edit = {"op": "add_capacitor", "at": {"node": "N4"}, "kvar": 1200, **extra}
        return what_if(small, [edit], load_levels=[1.0, 0.1]).result

    fixed = solve()
    wide = solve(switched={"on_pu": 0.9, "off_pu": 1.1})  # never switches: as a fixed bank
    narrow = solve(switched={"on_pu": 0.9, "off_pu": 0.95})  # always above its upper setting: drops out
    assert wide["resolved"][0]["state_by_level"] == {"1": "on", "0.1": "on"}
    assert narrow["resolved"][0]["state_by_level"] == {"1": "off", "0.1": "off"}
    assert wide["scenario"]["source_kvar"] == pytest.approx(fixed["scenario"]["source_kvar"], abs=0.01)
    assert narrow["scenario"]["source_kvar"] == pytest.approx(fixed["base"]["source_kvar"], abs=0.01)


def test_switched_capacitor_state_does_not_depend_on_the_order_of_levels(small):
    edit = {"op": "add_capacitor", "at": {"node": "N4"}, "kvar": 2500, "switched": {"on_pu": 0.95, "off_pu": 1.002}}
    one = what_if(small, [edit], load_levels=[1.0, 0.1]).result["by_level"]
    two = what_if(small, [edit], load_levels=[0.1, 1.0]).result["by_level"]
    for level in ("1", "0.1"):
        assert one[level]["scenario"]["source_kvar"] == pytest.approx(two[level]["scenario"]["source_kvar"], abs=1e-3)


@pytest.mark.parametrize("bad", [{"on_pu": 1.03, "off_pu": 0.98}, {"on": 0.98}])
def test_switched_settings_are_checked(small, bad):
    with pytest.raises(InvalidRequest, match="switched"):
        what_if(small, [{"op": "add_capacitor", "at": {"node": "N4"}, "kvar": 300, "switched": bad}])


SCHEDULE = [-50.0] * 6 + [0.0] * 12 + [66.0] * 4 + [0.0] * 2


def test_battery_follows_its_schedule_in_a_daily_study(small):
    edit = {"op": "add_der", "kind": "bess", "at": {"node": "N4"}, "kw": 100, "kwh": 400, "pf": 1.0}
    hours = {}
    for name, edits in {
        "none": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.0}],
        "scheduled": [{**edit, "schedule": SCHEDULE}],
    }.items():
        r = what_if(small, edits, studies=["losses_energy"]).result
        hours[name] = [h["source_kw"] for h in r["details"]["losses_energy"]["hourly"]]
    change = [b - a for a, b in zip(hours["none"], hours["scheduled"], strict=True)]
    assert change == pytest.approx([-v for v in SCHEDULE], abs=2.5)  # + discharge lowers what the source gives


def test_a_year_of_energy_follows_the_schedule_too(small):
    edit = {"op": "add_der", "kind": "bess", "at": {"node": "N4"}, "kw": 100, "kwh": 400, "pf": 1.0}
    r = what_if(small, [{**edit, "schedule": SCHEDULE}], studies=["yearly_energy"]).result
    assert r["summary"]["battery_discharged_mwh"] == pytest.approx(66 * 4 * 365 / 1000, rel=0.03)
    standby = 1.0 * 14  # kWh a day: OpenDSS counts 1 % of the rating in idle hours
    assert r["summary"]["battery_charged_mwh"] == pytest.approx((50 * 6 + standby) * 365 / 1000, rel=0.01)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schedule": [10.0] * 12}, "24 hourly values"),
        ({"schedule": [0.0] * 23 + [150.0]}, "more than its 100 kW rating"),
        ({"schedule": [-100.0] * 8 + [0.0] * 8 + [100.0] * 8}, "needs 1000 kWh of storage"),
    ],
)
def test_impossible_schedules_are_refused(small, change, message):
    edit = {"op": "add_der", "kind": "bess", "at": {"node": "N4"}, "kw": 100, "kwh": 400, **change}
    with pytest.raises(InvalidRequest, match=message):
        what_if(small, [edit])


def test_settings_without_effect_are_named(small):
    edits = [
        {"op": "set_source", "pu": 1.01, "kvll": 11},
        {"op": "add_der", "kind": "generator", "at": {"node": "N4"}, "kw": 50, "pf": 1.0, "schedule": [1.0] * 24},
        {"op": "add_load", "at": {"node": "N6"}, "kva": 50, "pf": 0.9, "label": "Mill"},
    ]
    r = what_if(small, edits).result
    by_index = {x["index"]: x for x in r["resolved"]}
    assert by_index[0]["ignored"] == ["kvll"] and by_index[1]["ignored"] == ["schedule"]
    assert "ignored" not in by_index[2]
    warnings = r["diagnostics"]["warnings"]
    assert len(warnings) == 3 and "N6 has no supply" in warnings[2]  # N6 is behind the open switch SW7
    assert digest(r)["warnings"] == warnings


# ---------------------------------------------------------------------------------------------- sweep
def test_sweep_reports_each_value_and_the_first_break(small):
    edit = {"op": "scale_load", "target": {"consumer_class": "Domestic"}}
    sweep = {"edit": 0, "field": "factor", "values": [1.0, 1.1, 1.3, 1.5]}
    out = what_if(small, [edit], sweep=sweep)
    s = out.result["details"]["sweep"]
    assert [row["value"] for row in s["rows"]] == sweep["values"]
    assert s["first_break"]["STUDY-PF-004"] == 1.3  # 20.4 kVA on a 25 kVA unit
    assert s["titles"].keys() == s["first_break"].keys()
    assert s["largest_without_new_violation"] == 1.1
    losses = [row["losses_kw"] for row in s["rows"]]
    assert losses == sorted(losses) and losses[0] < losses[-1]
    # the scenario itself is solved at the last value, and each row is what that scenario gives on its own
    assert out.result["scenario"]["losses_kw"] == losses[-1]
    alone = what_if(small, [{**edit, "factor": 1.1}]).result
    assert alone["scenario"]["losses_kw"] == losses[1]
    assert out.result["table"]["rows"][2]["cells"][-1].startswith("STUDY-PF-004")
    assert digest(out.result)["sweep"]["first_break"] == s["first_break"]


@pytest.mark.parametrize(
    ("sweep", "message"),
    [
        ({"edit": 3, "field": "kva", "values": [1]}, "1 edit"),
        ({"edit": 0, "field": "label", "values": [1]}, "sweep.field is one of"),
        ({"edit": 0, "field": "kvar", "values": [1]}, "does not use kvar"),
        ({"edit": 0, "field": "pf", "values": [0.9, 3]}, "less than or equal to 1"),
    ],
)
def test_sweeps_that_cannot_work_are_refused(small, sweep, message):
    with pytest.raises(ValueError, match=message):
        what_if(small, [{"op": "add_load", "at": {"node": "N4"}, "kva": 10}], sweep=sweep)


# ---------------------------------------------------------------------------------------------- compare_with
def test_compare_with_a_stored_study(small, tmp_path):
    store = ResultStore(tmp_path / "r")
    jobs = Jobs(store, 1, inline=True)

    def submit(factor: float, **extra) -> dict:
        edit = {"op": "scale_load", "target": {"feeder": True}, "factor": factor}
        sid, _ = jobs.submit({**small, "scenario": {"name": f"x{factor}", "edits": [edit]}, **extra})
        jobs.futures[sid].result(60)
        return store.result(sid)

    first = submit(1.2)
    second = submit(1.5, compare_with=first["study_id"])
    other = second["compared_with"]
    assert other["study_id"] == first["study_id"] and other["scenario_name"] == "x1.2" and other["same_network"]
    figures = other["by_level"]["1"]
    assert figures["other"]["load_kw"] == first["scenario"]["load_kw"]
    assert figures["delta"]["load_kw"] == pytest.approx(second["scenario"]["load_kw"] - first["scenario"]["load_kw"])
    assert second["base"]["load_kw"] < first["scenario"]["load_kw"]  # the base case is still there
    assert not errors(validator("study-result.schema.json"), second)
    assert digest(second)["compared_with"]["by_level"]["1"]["delta"]["load_kw"] > 0
    with pytest.raises(NotFound):
        submit(1.1, compare_with="st_missing")
    levels = submit(1.1, compare_with=first["study_id"], options={"load_levels": [0.5]})
    assert levels["status"] == "failed" and "load_levels they share" in levels["error"]
    jobs.shutdown()


def test_compare_with_needs_the_same_feeder(small):
    edit = {"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}
    req = StudyRequest(**small, scenario={"edits": [edit]}, compare_with="st_a")
    with pytest.raises(InvalidRequest, match="was not given"):
        run(req, "st_b")
    with pytest.raises(InvalidRequest, match="same feeder"):
        run(req, "st_b", {"study_id": "st_a", "status": "done", "feeder": "OTHER", "by_level": {"1": {}}})


# ---------------------------------------------------------------------------------------------- equipment
def test_equipment_a_scenario_asks_for():
    scenario = {
        "edits": [
            {"op": "replace_conductor", "target": {"section": "S2"}, "equipment_id": "BIG"},
            {"op": "replace_transformer", "device": "T3", "equipment_id": "TX"},
            {"op": "add_load", "at": {"node": "N4"}, "kva": 1},
        ]
    }
    assert scenario_equipment(scenario) == {("cable", "BIG"), ("overhead_line", "BIG"), ("transformer", "TX")}
    assert scenario_equipment(None) == set()


def test_borrowed_equipment_does_not_make_the_network_look_edited(small):
    """The same network with and without a library conductor that only the scenario uses has one revision."""
    network, equipment = small["network"], small["equipment"]
    earlier = what_if(small, [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.1}]).result
    big = {
        "type": "cable",
        "id": "BIG",
        "rated_current_a": 600,
        "params": {"r1_ohm_per_km": 0.05, "x1_ohm_per_km": 0.1},
    }
    edit = {"op": "replace_conductor", "target": {"section": "S1"}, "equipment_id": "BIG"}
    request = StudyRequest(
        network=network, equipment=[*equipment, big], scenario={"edits": [edit]}, compare_with="st_a"
    )  # fmt: skip
    r = run(request, "st_b", {**earlier, "study_id": "st_a"}).result
    assert r["input_revision"] == earlier["input_revision"] and r["compared_with"]["same_network"]
    # equipment the network does use still counts
    changed = [{**e, "rated_current_a": 1} if e["id"] == "CBL_300" else e for e in equipment]
    assert input_revision(network, changed) != input_revision(network, equipment) == earlier["input_revision"]


def test_conductor_that_is_not_on_the_feeder_yet(small):
    edit = {"op": "replace_conductor", "target": {"section": "S2"}, "equipment_id": "OH_BIG"}
    with pytest.raises(UnknownId, match="overhead_line:OH_BIG"):
        what_if(small, [edit])
    small["equipment"].append(
        {"type": "overhead_line", "id": "OH_BIG", "rated_current_a": 600, "params": {"r1_ohm_per_km": 0.05, "x1_ohm_per_km": 0.3}}
    )  # fmt: skip
    assert what_if(small, [edit]).result["delta"]["losses_kw"] < 0
    # a cable section takes an overhead line id as well: its impedance and rating count, and the card says so
    out = what_if(small, [{**edit, "target": {"section": "S1"}}]).result
    assert out["resolved"][0]["note"] == "cable replaced by overhead line" and out["delta"]["losses_kw"] != 0
