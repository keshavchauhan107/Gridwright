"""Export + engine: hand-checked numbers, energy balance, voltage levels, topology."""

from __future__ import annotations

import cmath
import math

import pytest

from gridwright_study.core.engine import Engine
from gridwright_study.core.export import export_feeder
from gridwright_study.core.feeder import build_feeder


def solve(data: dict, mult: float = 1.0):
    feeder = build_feeder(data["network"], data["equipment"])
    eng = Engine(export_feeder(feeder))
    eng.compile()
    return feeder, eng, eng.solve(mult)


def two_bus(r_ohm_km: float, x_ohm_km: float, km: float, kw: float, kvar: float) -> dict:
    return {
        "network": {
            "feeder_code": "HAND-1",
            "head_node_id": "A",
            "source": {
                "id": "s",
                "node_id": "A",
                "kvll": 11.0,
                "impedance": {"r1": 1e-4, "x1": 1e-4, "r0": 1e-4, "x0": 1e-4},
            },
            "nodes": [{"id": "A"}, {"id": "B"}],
            "sections": [{"id": "S", "from_node": "A", "to_node": "B", "phase": "ABC"}],
            "devices": [
                {
                    "id": "L",
                    "type": "cable",
                    "section_id": "S",
                    "location": "body",
                    "equipment_id": "C",
                    "length_m": km * 1000,
                },
                {"id": "P", "type": "spot_load", "section_id": "S", "location": "to"},
            ],
            "loads": [
                {
                    "device_id": "P",
                    "customer_id": "P",
                    "kva": math.hypot(kw, kvar),
                    "power_factor_pct": kw / math.hypot(kw, kvar) * 100,
                    "phase": "ABC",
                }
            ],
        },
        "equipment": [
            {
                "type": "cable",
                "id": "C",
                "rated_current_a": 400,
                "params": {
                    "r1_ohm_per_km": r_ohm_km,
                    "x1_ohm_per_km": x_ohm_km,
                    "r0_ohm_per_km": r_ohm_km,
                    "x0_ohm_per_km": x_ohm_km,
                },
            }
        ],
    }


def test_voltage_drop_matches_hand_calculation():
    """Balanced constant-power load at the end of one line: fixed-point solve of V2 = V1 - Z * conj(S / V2)."""
    data = two_bus(0.3, 0.35, 5.0, 2000.0, 900.0)
    _, _, snap = solve(data)
    z = complex(0.3, 0.35) * 5.0
    v1 = 11_000 / math.sqrt(3)
    s_phase = complex(2000e3, 900e3) / 3
    v2 = complex(v1, 0)
    for _ in range(100):
        v2 = v1 - z * (s_phase / v2).conjugate()
    expected = abs(v2) / v1
    assert snap.converged
    assert snap.node_vmin_pu["B"] == pytest.approx(expected, abs=2e-4)
    current = abs(s_phase / v2)
    assert snap.section_current_a["S"] == pytest.approx(current, rel=2e-3)
    assert snap.losses_kw == pytest.approx(3 * current**2 * z.real / 1000, rel=5e-3)
    assert cmath.isclose(1, 1)


def test_energy_balance(small):
    _, _, snap = solve(small)
    assert snap.converged
    assert snap.source_kw == pytest.approx(snap.load_kw + snap.losses_kw, rel=5e-3)


def test_transformers_change_voltage_level(small):
    feeder, _, snap = solve(small)
    assert feeder.node_kv_ln["N2L"] == pytest.approx(0.433 / math.sqrt(3), rel=1e-4)
    assert feeder.node_kv_ln["N3L"] == pytest.approx(0.24, rel=1e-4)  # single-phase unit: winding voltage
    assert 0.95 < snap.node_vmin_pu["N2L"] < 1.0
    assert 0.95 < snap.node_vmin_pu["N3L"] < 1.0
    assert snap.transformer_loading_pct["transformer:T3"] == pytest.approx(150 / 250 * 100, rel=0.05)
    assert snap.transformer_loading_pct["transformer:T5"] == pytest.approx(20 / 25 * 100, rel=0.05)


def test_single_phase_lateral_and_reversed_section(small):
    feeder, _, _ = solve(small)
    assert feeder.node_phases["N3"] == ("B",)
    s4 = feeder.sections["S4"]
    assert s4.upstream == "N2" and s4.reversed


def test_open_switch_deenergises_without_counting_as_dead(small):
    feeder, _, snap = solve(small)
    assert set(snap.off_nodes) == {"N5", "N6"}
    assert snap.dead_nodes == []
    assert "N5" not in feeder.energised


def test_missing_data_becomes_assumptions(small):
    eq = [e for e in small["equipment"] if e["id"] != "OH_100"]
    small["network"]["source"]["impedance"] = None
    feeder, _, snap = solve({"network": small["network"], "equipment": eq})
    fields = {(a.element, a.field) for a in feeder.assumptions}
    assert ("equipment:OH_100", "r1_x1_ohm_per_km") in fields
    assert ("source", "fault_level") in fields
    assert snap.converged


def test_dss_names_are_safe_for_odd_platform_ids(small):
    net = small["network"]
    ren = {"N1": "-100232.33_1191763.317", "N2": "RVSD-11KV - RIVERSIDE.6"}
    for n in net["nodes"]:
        n["id"] = ren.get(n["id"], n["id"])
    for s in net["sections"]:
        s["from_node"] = ren.get(s["from_node"], s["from_node"])
        s["to_node"] = ren.get(s["to_node"], s["to_node"])
    _, _, snap = solve(small)
    assert snap.converged
    assert ren["N2"] in snap.node_vmin_pu
