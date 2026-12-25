"""Writes tests/fixtures/small_feeder.json: a synthetic 11 kV feeder that exercises every element kind.

    SRC ─S1 cable 2 km─ N1 ─S2 OH 1.5 km─ N2 ─S3 DT 250 kVA 3ph─ N2L (LV, 150 kVA load)
                         │                  └─S4 OH 1 km phase B─ N3 ─S5 DT 25 kVA 1ph─ N3L (LV, 20 kVA load)
                         └─S6 cable 1 km─ N4 (400 kVA MV load, capacitor 150 kvar) ─S7 switch N/O─ N5 ─S8 OH─ N6 (50 kVA)

Run it to regenerate; the JSON is committed so tests do not depend on this script.
"""

from __future__ import annotations

import json
from pathlib import Path

LON, LAT = 77.20, 28.60  # any point; metres -> degrees below
DEG_PER_M = 1 / 111_000


def pt(x_m: float, y_m: float) -> list[float]:
    return [round(LON + x_m * DEG_PER_M, 7), round(LAT + y_m * DEG_PER_M, 7)]


def build() -> dict:
    nodes = {
        "SRC": (0, 0),
        "N1": (2000, 0),
        "N2": (3500, 0),
        "N2L": (3520, 10),
        "N3": (3500, 1000),
        "N3L": (3510, 1010),
        "N4": (2000, -1000),
        "N5": (2000, -1010),
        "N6": (2000, -2010),
    }
    network = {
        "feeder_code": "TEST-11KV-000001",
        "head_node_id": "SRC",
        "source": {
            "id": "SRC-1",
            "node_id": "SRC",
            "equipment_id": "TEST_SRC",
            "kvll": 11.0,
            "operating_kv_ln": [6.3509, 6.3509, 6.3509],
            "impedance": {"r1": 0.05, "x1": 0.4, "r0": 0.15, "x0": 1.2},
        },
        "nodes": [{"id": k, "lonlat": pt(*v), "label": f"Node {k}"} for k, v in nodes.items()],
        "sections": [
            {"id": "S1", "from_node": "SRC", "to_node": "N1", "phase": "ABC", "vertices": []},
            {"id": "S2", "from_node": "N1", "to_node": "N2", "phase": "ABC", "vertices": []},
            {"id": "S3", "from_node": "N2", "to_node": "N2L", "phase": "ABC", "vertices": []},
            {"id": "S4", "from_node": "N3", "to_node": "N2", "phase": "B", "vertices": []},  # drawn reversed
            {"id": "S5", "from_node": "N3", "to_node": "N3L", "phase": "B", "vertices": []},
            {"id": "S6", "from_node": "N1", "to_node": "N4", "phase": "ABC", "vertices": []},
            {"id": "S7", "from_node": "N4", "to_node": "N5", "phase": "ABC", "vertices": []},
            {"id": "S8", "from_node": "N5", "to_node": "N6", "phase": "ABC", "vertices": []},
        ],
        "devices": [
            {
                "id": "CB1",
                "type": "breaker",
                "section_id": "S1",
                "location": "from",
                "equipment_id": "TEST_CB",
                "state": "closed",
            },
            {
                "id": "C1",
                "type": "cable",
                "section_id": "S1",
                "location": "body",
                "equipment_id": "CBL_300",
                "length_m": 2000,
                "state": "closed",
                "attributes": {"parallel_cables": 1},
            },
            {
                "id": "L2",
                "type": "overhead_line",
                "section_id": "S2",
                "location": "body",
                "equipment_id": "OH_100",
                "length_m": 1500,
                "state": "closed",
            },
            {
                "id": "F3",
                "type": "fuse",
                "section_id": "S3",
                "location": "from",
                "equipment_id": "FUSE_40",
                "state": "closed",
            },
            {
                "id": "T3",
                "type": "transformer",
                "section_id": "S3",
                "location": "to",
                "equipment_id": "3P_11/0.433KV_250KVA",
                "state": "closed",
                "normal_feeding_node": "N2",
            },
            {"id": "LD3", "type": "spot_load", "section_id": "S3", "location": "to", "state": "closed"},
            {
                "id": "L4",
                "type": "overhead_line",
                "section_id": "S4",
                "location": "body",
                "equipment_id": "OH_100",
                "length_m": 1000,
                "state": "closed",
            },
            {
                "id": "T5",
                "type": "transformer",
                "section_id": "S5",
                "location": "to",
                "equipment_id": "1P_6.35/0.24KV_25KVA",
                "state": "closed",
            },
            {"id": "LD5", "type": "spot_load", "section_id": "S5", "location": "to", "state": "closed"},
            {
                "id": "C6",
                "type": "cable",
                "section_id": "S6",
                "location": "body",
                "equipment_id": "CBL_300",
                "length_m": 1000,
                "state": "closed",
            },
            {"id": "LD6", "type": "spot_load", "section_id": "S6", "location": "to", "state": "closed"},
            {
                "id": "CAP6",
                "type": "shunt_capacitor",
                "section_id": "S6",
                "location": "to",
                "equipment_id": "CAP_150",
                "state": "closed",
            },
            {
                "id": "SW7",
                "type": "switch",
                "section_id": "S7",
                "location": "body",
                "equipment_id": "SW_400",
                "state": "open",
            },
            {
                "id": "L8",
                "type": "overhead_line",
                "section_id": "S8",
                "location": "body",
                "equipment_id": "OH_100",
                "length_m": 1000,
                "state": "closed",
            },
            {"id": "LD8", "type": "spot_load", "section_id": "S8", "location": "to", "state": "closed"},
        ],
        "loads": [
            {
                "device_id": "LD3",
                "customer_id": "CUST3",
                "consumer_class": "Domestic",
                "kva": 150,
                "power_factor_pct": 90,
                "phase": "ABC",
            },
            {
                "device_id": "LD5",
                "customer_id": "CUST5",
                "consumer_class": "Domestic",
                "kva": 20,
                "power_factor_pct": 95,
                "phase": "B",
            },
            {
                "device_id": "LD6",
                "customer_id": "CUST6",
                "consumer_class": "Industrial",
                "kva": 400,
                "power_factor_pct": 85,
                "phase": "ABC",
            },
            {
                "device_id": "LD8",
                "customer_id": "CUST8",
                "consumer_class": "Domestic",
                "kva": 50,
                "power_factor_pct": 90,
                "phase": "ABC",
            },
        ],
    }
    equipment = [
        {"type": "source", "id": "TEST_SRC", "params": {"desired_kv": 11.0}},
        {"type": "breaker", "id": "TEST_CB", "rated_current_a": 630, "params": {"interrupting_ka": 25000.0}},
        {
            "type": "cable",
            "id": "CBL_300",
            "rated_current_a": 354,
            "phases": 3,
            "params": {
                "r1_ohm_per_km": 0.1,
                "x1_ohm_per_km": 0.092,
                "r0_ohm_per_km": 0.1,
                "x0_ohm_per_km": 0.234,
                "b1_us_per_km": 103.7,
                "b0_us_per_km": 103.7,
            },
        },
        {
            "type": "overhead_line",
            "id": "OH_100",
            "rated_current_a": 300,
            "phases": 3,
            "params": {"r1_ohm_per_km": 0.3, "x1_ohm_per_km": 0.35, "r0_ohm_per_km": 0.45, "x0_ohm_per_km": 1.4},
        },
        {"type": "fuse", "id": "FUSE_40", "rated_current_a": 40, "params": {}},
        {
            "type": "transformer",
            "id": "3P_11/0.433KV_250KVA",
            "rated_kva": 250,
            "phases": 3,
            "params": {
                "primary_kv": 11.0,
                "secondary_kv": 0.433,
                "z1_pct": 4.5,
                "xr_ratio": 5.0,
                "no_load_loss_kw": 0.5,
            },
        },
        {
            "type": "transformer",
            "id": "1P_6.35/0.24KV_25KVA",
            "rated_kva": 25,
            "phases": 1,
            "params": {"primary_kv": 6.35, "secondary_kv": 0.24, "z1_pct": 4.0, "xr_ratio": 3.0},
        },
        {"type": "shunt_capacitor", "id": "CAP_150", "params": {"kvar": 150.0, "connection": "WYE"}},
        {"type": "switch", "id": "SW_400", "rated_current_a": 400, "params": {}},
        {
            "type": "cable",
            "id": "CBL_630",
            "rated_current_a": 520,
            "phases": 3,
            "params": {"r1_ohm_per_km": 0.047, "x1_ohm_per_km": 0.08, "r0_ohm_per_km": 0.1, "x0_ohm_per_km": 0.2},
        },
        {
            "type": "transformer",
            "id": "3P_11/0.433KV_400KVA",
            "rated_kva": 400,
            "phases": 3,
            "params": {"primary_kv": 11.0, "secondary_kv": 0.433, "z1_pct": 4.5, "xr_ratio": 5.0},
        },
    ]
    return {"network": network, "equipment": equipment}


if __name__ == "__main__":
    out = Path(__file__).with_name("small_feeder.json")
    out.write_text(json.dumps(build(), indent=1), encoding="utf-8")
    print(f"wrote {out}")
