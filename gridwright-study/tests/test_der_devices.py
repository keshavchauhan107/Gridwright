"""Stored PV, battery and generator devices (platform device types ``pv``, ``bess``, ``generator``).

A DER stored in the network must solve exactly like the same DER added by a what-if ``add_der`` edit, so a study
recommendation applied to the platform gives the result the study promised.
"""

from __future__ import annotations

import opendssdirect as dss
import pytest

from gridwright_study.core.engine import Engine
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import build_feeder
from gridwright_study.core.scenario import Composer
from gridwright_study.model import Scenario, StudyRequest
from gridwright_study.studies import run


def with_der(small: dict, node: str, dtype: str, **attrs) -> dict:
    """``small`` with a DER at ``node``, drawn as the platform applies an ``add_der`` recommendation: a node, a
    short section from ``node`` and the device at its ``to`` end, ratings in the attributes."""
    net = small["network"]
    phase = next((s["phase"] for s in net["sections"] if s["to_node"] == node), "ABC")
    net["nodes"].append({"id": f"{node}-DER"})
    net["sections"].append({"id": f"DER-{node}", "from_node": node, "to_node": f"{node}-DER", "phase": phase})
    net["devices"].append(
        {
            "id": f"DER-{node}",
            "type": dtype,
            "section_id": f"DER-{node}",
            "location": "to",
            "state": "closed",
            "attributes": {**attrs, "added_by": "gridwright-study"},
        }
    )
    return small


def solve_stored(data: dict, mult: float = 1.0):
    engine = Engine(export_feeder(build_feeder(data["network"], data["equipment"])))
    engine.compile()
    return engine, engine.solve(mult)


def solve_what_if(data: dict, edit: dict, mult: float = 1.0):
    engine = Engine(export_feeder(build_feeder(data["network"], data["equipment"])))
    engine.compile()
    comp = Composer(engine.export, data["equipment"], engine)
    cmds, _ = comp.compose(Scenario(edits=[edit]))
    for cmd in cmds:
        engine.command(cmd)
    return engine, engine.solve(mult)


def jumper_losses(engine: Engine, section: str) -> tuple[float, float]:
    """kW, kvar lost in a section's jumper (the stored DER's own section: a 1 milliohm OpenDSS ``switch=yes``
    line the what-if does not have)."""
    full = engine.names.section_head[section]
    assert engine.names.elements[full].kind == "jumper"
    dss.Circuit.SetActiveElement(full)
    loss = dss.CktElement.Losses()
    return loss[0] / 1000, loss[1] / 1000


def der_output_kw(engine: Engine) -> float:
    """Active power the stored DER elements put into the network (kW), read from the elements themselves."""
    out = 0.0
    for full, ref in engine.names.elements.items():
        if ref.kind == "der":
            dss.Circuit.SetActiveElement(full)
            out -= sum(dss.CktElement.Powers()[0::2])
    return out


def assert_same(a, b, nodes, jumper: tuple[float, float] = (0.0, 0.0)) -> None:
    """``a`` (stored) solves like ``b`` (what-if), apart from the losses of the stored DER's jumper."""
    assert a.converged and b.converged
    jumper_kw, jumper_kvar = jumper
    assert 0 <= jumper_kw < 0.1 and 0 <= jumper_kvar < 0.1
    for n in nodes:
        assert a.node_vmin_pu[n] == pytest.approx(b.node_vmin_pu[n], abs=1e-5), n
        assert a.node_vmax_pu[n] == pytest.approx(b.node_vmax_pu[n], abs=1e-5), n
    assert a.losses_kw - jumper_kw == pytest.approx(b.losses_kw, rel=1e-4, abs=1e-3)
    assert a.source_kw - jumper_kw == pytest.approx(b.source_kw, rel=1e-4, abs=1e-3)
    assert a.source_kvar - jumper_kvar == pytest.approx(b.source_kvar, rel=1e-4, abs=1e-3)
    for k in ("load_kw", "der_kw"):
        assert getattr(a, k) == pytest.approx(getattr(b, k), rel=1e-4, abs=1e-3), k
    for sid, pct in b.section_loading_pct.items():
        assert a.section_loading_pct[sid] == pytest.approx(pct, abs=1e-3), sid


CASES = [
    ("pv", {"kw": 2000}, {"kind": "pv", "kw": 2000}),
    ("pv", {"kw": 1500, "pf": 0.95, "control_mode": "volt_var"},
     {"kind": "pv", "kw": 1500, "pf": 0.95, "control": {"mode": "volt_var"}}),
    ("pv", {"kw": 1500, "kva": 1800, "control_mode": "volt_watt"},
     {"kind": "pv", "kw": 1500, "kva": 1800, "control": {"mode": "volt_watt"}}),
    ("bess", {"kw": 500, "kwh": 1000, "dispatch_mode": "discharge"}, {"kind": "bess", "kw": 500, "kwh": 1000}),
    ("bess", {"kw": 400, "kwh": 800, "dispatch_mode": "charge"}, {"kind": "bess", "kw": -400, "kwh": 800}),
    ("generator", {"kw": 800, "pf": 0.9}, {"kind": "generator", "kw": 800, "pf": 0.9}),
]  # fmt: skip


@pytest.mark.parametrize(("dtype", "attrs", "edit"), CASES)
@pytest.mark.parametrize("mult", [1.0, 0.1])
def test_stored_der_solves_like_the_same_what_if_der(small, dtype, attrs, edit, mult):
    nodes = [n["id"] for n in small["network"]["nodes"] if n["id"] not in ("N5", "N6")]  # N5, N6: behind open SW7
    _, what_if = solve_what_if(small, {"op": "add_der", "at": {"node": "N4"}, **edit}, mult)
    engine, stored = solve_stored(with_der(small, "N4", dtype, **attrs), mult)
    assert_same(stored, what_if, nodes, jumper_losses(engine, "DER-N4"))
    assert abs(der_output_kw(engine)) > 1
    refs = [r for r in engine.names.elements.values() if r.kind == "der"]
    assert [r.device for r in refs] == [f"{dtype}:DER-N4"] and refs[0].section == "DER-N4"


def test_stored_pv_changes_the_base_case(small):
    _, base = solve_stored(small, 0.1)
    engine, pv = solve_stored(with_der(small, "N4", "pv", kw=2000), 0.1)
    assert der_output_kw(engine) == pytest.approx(2000, rel=0.02)
    assert pv.source_kw < base.source_kw - 1500
    assert pv.node_vmax_pu["N4"] > base.node_vmax_pu["N4"]


def test_der_without_rating_is_skipped_and_said(small):
    data = with_der(small, "N4", "bess", dispatch_mode="discharge")
    feeder = build_feeder(data["network"], data["equipment"])
    ex = export_feeder(feeder)
    assert not any(c.startswith("New Storage.") for c in ex.commands)
    assert any(a.element == "bess:DER-N4" and a.field == "kw" for a in feeder.assumptions)


def test_idle_and_scheduled_batteries_do_not_dispatch(small):
    data = with_der(small, "N4", "bess", kw=500, kwh=1000, dispatch_mode="schedule", schedule=[100] * 24)
    feeder = build_feeder(data["network"], data["equipment"])
    ex = export_feeder(feeder)
    assert any(c.startswith("New Storage.") and "State=IDLING" in c for c in ex.commands)
    assert any(a.element == "bess:DER-N4" and a.field == "dispatch" for a in feeder.assumptions)


def test_studies_run_on_a_feeder_with_stored_der(small):
    """The engineering studies (fault, harmonics, hosting) accept a circuit that already has DER."""
    with_der(small, "N4", "pv", kw=1000, control_mode="volt_var")
    with_der(small, "N2", "generator", kw=300)
    for study in ("powerflow", "protection_adequacy", "harmonics", "hosting_capacity"):
        req = StudyRequest(network=small["network"], equipment=small["equipment"], study_type=study,
                           options={"nodes": ["N2"], "step_kw": 200} if study == "hosting_capacity" else {})  # fmt: skip
        r = run(req, f"s_{study}").result
        assert r.get("status", "succeeded") != "failed", study


def test_der_on_a_deenergised_node_does_not_break_the_solve(small):
    """N6 is behind the open switch SW7: the DER is compiled, the feeder still solves."""
    _, snap = solve_stored(with_der(small, "N6", "pv", kw=200))
    assert snap.converged
