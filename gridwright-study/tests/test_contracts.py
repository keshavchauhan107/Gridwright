"""Results, overlays and requests validate against docs/contracts; vendored schemas match the platform's."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contract_checks import errors, validator
from gridwright_study.model import StudyRequest
from gridwright_study.studies import run

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def outcomes():
    small = json.loads((ROOT / "tests" / "fixtures" / "small_feeder.json").read_text(encoding="utf-8"))
    plain = run(StudyRequest(network=small["network"], equipment=small["equipment"], study_type="powerflow"), "st_a")
    what = run(
        StudyRequest(
            network=small["network"],
            equipment=small["equipment"],
            scenario={"edits": [{"op": "add_der", "kind": "pv", "kw": 12000, "at": {"node": "N2"}}]},
            studies=["der_impact"],
        ),
        "st_b",
    )
    phase2 = [
        run(StudyRequest(network=small["network"], equipment=small["equipment"], study_type=t), f"st_{i}")
        for i, t in enumerate(
            (
                "protection_adequacy",
                "capacitor_placement",
                "hosting_capacity",
                "bess_siting",
                "losses_energy",
                "contingency_n1",
                "voltage_regulation",
                "unbalance",
                "harmonics",
                "reliability",
                "protection_coordination",
                "arc_flash",
                "yearly_energy",
            )
        )
    ]
    motor = run(
        StudyRequest(network=small["network"], equipment=small["equipment"], study_type="motor_starting",
                     options={"node": "N4", "kw": 1000}),
        "st_m",
    )  # fmt: skip
    return small, [plain, what, *phase2, motor, *_settings(small, plain)]


def _settings(small: dict, earlier):
    """What-ifs with the optional parts of a result: a sweep, a far place, a switched bank, warnings, a comparison."""
    lon, lat = next(n["lonlat"] for n in small["network"]["nodes"] if n["id"] == "N5")
    far = {"place": {"lonlat": [lon + 0.03, lat], "label": "Farm"}}
    edits = [
        {"op": "add_load", "at": far, "kva": 500},
        {"op": "add_capacitor", "at": {"node": "N4"}, "kvar": 300, "switched": {}},
        {"op": "set_source", "pu": 1.0, "kvll": 11},
    ]
    sweep = {"edit": 0, "field": "kva", "values": [100, 6000]}
    for n, scenario in enumerate(({"edits": edits}, {"edits": [{"op": "add_load", "at": far}], "sweep": sweep})):
        body = {"network": small["network"], "equipment": small["equipment"], "scenario": scenario}
        yield run(StudyRequest(**body, compare_with="st_a"), f"st_w{n}", earlier.result)


def test_results_and_overlays_match_contracts(outcomes):
    _, outs = outcomes
    rv, ov = validator("study-result.schema.json"), validator("overlay.schema.json")
    for o in outs:
        assert errors(rv, json.loads(json.dumps(o.result))) == []
        for overlay in o.overlays.values():
            assert errors(ov, overlay) == []


def test_optional_parts_are_in_the_checked_results(outcomes):
    """The results above are checked against the contract; this makes sure these parts are among them."""
    settings, swept = (o.result for o in outcomes[1][-2:])
    load, bank, source = sorted(settings["resolved"], key=lambda r: r["index"])
    assert load["connection"] and bank["state_by_level"] and source["ignored"] == ["kvll"]
    assert settings["compared_with"]["same_network"]
    assert swept["details"]["sweep"]["first_break"] and swept["tables"]["kinds"]
    assert any(f.get("place") == "Farm" for f in swept["violations_new"])


def test_scenarios_match_contract():
    v = validator("scenario.schema.json")
    load = {"op": "scale_load", "target": {"feeder": True}}
    assert errors(v, {"edits": [load], "sweep": {"field": "factor", "values": [1.1, 1.2]}}) == []
    assert errors(v, {"edits": [load], "sweep": {"field": "phases", "values": [1]}})
    assert errors(v, {"edits": [load], "sweep": {"field": "factor", "values": [1.0] * 31}})


def test_overlay_ids_exist_in_the_network(outcomes):
    small, outs = outcomes
    net = small["network"]
    known = (
        {f"node:{n['id']}" for n in net["nodes"]}
        | {f"section:{s['id']}" for s in net["sections"]}
        | {f"{d['type']}:{d['id']}" for d in net["devices"]}
    )
    for o in outs:
        for overlay in o.overlays.values():
            unknown = [v["id"] for v in overlay["values"] if v["id"] not in known]
            assert unknown == [], overlay["name"]
            refs = [m["properties"]["ref"] for m in overlay["markers"]["features"]]
            assert all(r in known for r in refs)


def test_requests_match_contract(outcomes):
    small, _ = outcomes
    v = validator("study-request.schema.json")
    body = StudyRequest(
        network=small["network"],
        equipment=small["equipment"],
        scenario={"edits": [{"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}]},
    ).model_dump(mode="json", exclude_none=True)
    assert errors(v, body) == []


def test_vendored_schemas_have_not_drifted():
    platform = ROOT.parent / "docs" / "nahb-schema"
    if not platform.exists():
        pytest.skip("platform repo not beside gridwright-study")
    for name in ("network.schema.json", "equipment.schema.json"):
        ours = json.loads((ROOT / "schema" / name).read_text(encoding="utf-8"))
        theirs = json.loads((platform / name).read_text(encoding="utf-8"))
        assert ours == theirs, f"{name} drifted: copy ../docs/nahb-schema/{name} into schema/"
