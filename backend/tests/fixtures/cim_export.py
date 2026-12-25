"""A small synthetic CIM terminal export covering every importer mapping path (one 17.28 kV circuit)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

MRID = "FEEDER-MRID-1"
ROUTE = {"type": "LineString", "coordinates": [[-118.100, 33.9], [-118.101, 33.9], [-118.102, 33.9]]}


def _row(
    equipment: str, linked: str, up: str | None, node: str, down: str | None, **values: Any
) -> dict[str, Any]:
    return {
        "feeder_mrid": MRID,
        "circuit_key": "CKT_100_00042",
        "conducting_equipmentid": equipment,
        "connectivity_nodeid": node,
        "linked_equiptype": linked,
        "upstream_connectivitynodeid": up or "NULL",
        "downstream_connectivitynodeid": down or "NULL",
        **values,
    }


ROWS = [
    _row(
        "BRK-1",
        "CIRCUIT HEAD BREAKER",
        None,
        "cbr_1",
        "-8888881",
        externalgrid_nominal_voltage="17.28",
        externalgrid_sc_mva="100",
        externalgrid_rx="0.1",
        externalgrid_x0x="1.0",
        externalgrid_r0x0="0.05",
        externalgrid_vm_pu="1.03",
    ),
    _row(
        "LINE-1",
        "OH_PRIMARY_CONDUCTOR",
        "-8888881",
        "10",
        "10",
        line_connected_phase="ABCN",
        aclinesegmentasset_conductorlength_seg_gg_km="0.2",
        aclinesegment_r_value_ohm_per_km="0.708",
        aclinesegment_x_value_ohm_per_km="0.503",
        aclinesegment_r0_value_ohm_per_km="0.886",
        aclinesegment_x0_value_ohm_per_km="1.907",
        aclinesegment_ratedcurrent_value_ka="0.28",
        geometry=json.dumps(
            [{"feature_type": "ROUTE", "geometry_type": "LineString", "geometry_coordinates": str(ROUTE)}]
        ),
    ),
    _row(
        "LINE-2",
        "OH_PRIMARY_CONDUCTOR",
        "10",
        "12",
        "12",
        line_connected_phase="AC",
        aclinesegmentasset_conductorlength_seg_gg_km="0.05",
        aclinesegment_r_value_ohm_per_km="1.63",
        aclinesegment_x_value_ohm_per_km="0.53",
        aclinesegment_ratedcurrent_value_ka="0.14",
    ),
    _row(
        "CAB-1",
        "OH_TRANSFORMER_LOCATION",
        "12",
        "13",
        "13",
        switch_connected_phase="ABC",
        switch_status_value="TRUE",
        switch_ratedcurrent_value="0.6",
    ),
    _row(
        "CUT-1",
        "CUTOUT",
        "13",
        "14",
        "14",
        switch_connected_phase="AC",
        switch_status_value="TRUE",
        switch_ratedcurrent_value="0.005",
    ),
    _row(
        "XF-1",
        "OH_TRANSFORMER",
        "14",
        "14",
        "-99999914",
        xfrmr_connected_phase="AC",
        xfrmrassetinfo_normalmva="0.05",
        xfrmrassetinfo_highsideu_value="16.34",
        xfrmrassetinfo_lowsideu_value="0.24",
        xfrmr_vector_group="Dyn1",
        xfrmr_hv_connection_type="D",
        xfrmr_lv_connection_type="Yg",
        xfrmropinfo_vsc="2.0",
    ),
    _row(
        "XF-1_LOAD",
        "LOAD",
        "-99999914",
        "14",
        None,
        load_connected_phase="AC",
        load_p_mw="0.01,0.01,0.01",
        load_q_mvar="0.005,0.005,0.005",
        load_type="RESIDENTIAL",
    ),
    _row(
        "PV-1",
        "SGEN",
        "-99999914",
        "14",
        None,
        sgen_sn_mva="0.02",
        sgen_type="PHOTOVOLTAIC",
        sgen_connected_phase="AC",
    ),
    _row(
        "CAP-1",
        "CAPACITOR_BANK",
        "10",
        "10",
        "-77777710",
        shunt_connected_phase="ABC",
        capacitorbankassetinfo_assetinfodetail_rating_mvar="0.3",
        shunt_vn_kv="16",
        shunt_control_mode="SWITCHED",
        shunt_v_thr_on="0.975",
        shunt_v_thr_off="1.05",
    ),
    _row(
        "ALPHA$BRAVO_PS1$PS1",
        "TIE_CABLE",
        "10",
        "10",
        "-77777720",
        switch_status_value="FALSE",
        switch_connected_phase="ABC",
        switch_ratedcurrent_value="0.6",
    ),
    _row("EB-1", "ENDBELL", "12", "12", "-77777712"),
]


def write_cim_export(folder: Path) -> Path:
    columns = sorted({k for r in ROWS for k in r})
    with (folder / "combined.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, restval="NULL")
        writer.writeheader()
        writer.writerows(ROWS)
    return folder
