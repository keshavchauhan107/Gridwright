"""A small, synthetic CYME database used by unit tests.

Feeder RVSD-11KV-000001 (substation RVSD, sub-region HILLTOP):

    N0 (head) --S1 [breaker@from + trunk cable]--> N1 (RMU bus)
    N1 --S2 [busbar + switch@from]--> N2
    N2 --S3 [1P tap cable phase A + fuse@from + DT@to]--> N3
    N3 --S4 [spot load]--> N4
    N1 --S5 [busbar + open tie switch@to]--> NT (shared with feeder 2)

Feeder HLTP-11KV-000002_ALPHA (substation HLTP SSTN alias) shares node NT.
"""

from __future__ import annotations

from typing import Any

EQUIPMENT_TABLES: dict[str, list[dict[str, Any]]] = {
    "CYMEQCABLE": [
        {
            "EquipmentId": "11KV_3P_300_AL_XLPE",
            "NominalRating": 354.0,
            "LevelKV": 11.0,
            "PositiveSequenceResistance": 0.1,
            "PositiveSequenceReactance": 0.092,
            "FirstRating": 354.0,
        },
        {
            "EquipmentId": "6.35KV_1P_1C X 95 SQ.MM",
            "NominalRating": 230.0,
            "LevelKV": 6.35,
            "PositiveSequenceResistance": 0.32,
            "PositiveSequenceReactance": 0.112,
        },
        {"EquipmentId": "NA", "NominalRating": 100.0, "LevelKV": 11.0},
    ],
    "CYMEQOVERHEADLINE": [{"EquipmentId": "11KV_BUSBAR_AL", "NominalRating": 800.0}],
    "CYMEQTRANSFORMER": [
        {
            "EquipmentId": "1P_6.35/0.24KV_25KVA",
            "PhaseType": 1,
            "NominalRatingKVA": 25.0,
            "PrimaryVoltageKVLL": 6.35,
            "SecondaryVoltageKVLL": 0.24,
            "PosSeqImpedancePercent": 4.0,
        },
        {
            "EquipmentId": "3P_11/0.415KV_630KVA",
            "PhaseType": 2,
            "NominalRatingKVA": 630.0,
            "PrimaryVoltageKVLL": 11.0,
            "SecondaryVoltageKVLL": 0.415,
        },
        {
            "EquipmentId": "3P_0/0_990KVA",
            "PhaseType": 2,
            "NominalRatingKVA": 990.0,
            "PrimaryVoltageKVLL": 11.0,
            "SecondaryVoltageKVLL": 0.433,
        },
    ],
    "CYMEQFUSE": [{"EquipmentId": "11KV_3P_10A", "RatedCurrent": 10.0, "RatedVoltage": 11.0}],
    "CYMEQBREAKER": [
        {
            "EquipmentId": "11KV_3P_1250A",
            "RatedCurrent": 1250.0,
            "RatedVoltage": 11.0,
            "InterruptingRating": 25.0,
        }
    ],
    "CYMEQSWITCH": [{"EquipmentId": "11KV_3P_400A", "RatedCurrent": 400.0, "RatedVoltage": 11.0}],
    "CYMEQSOURCE": [{"EquipmentId": "RIVERSIDE GRID_11KV", "NominalKVLL": 11.0, "NominalCapacityMVA": 100.0}],
    "CYMEQWINDMODEL": [{"EquipmentId": "WIND-1"}],
}

LCC_WKT = (
    '\r\nPROJCS["Lambert Conformal Conic Projection for India, Meter",GEOGCS["WGS 84",DATUM["WGS_1984",'
    'SPHEROID["World Geodetic System of 1984, \r\nGEM10C",6378137,298.257223563,AUTHORITY["EPSG","7030"]],'
    'AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433],'
    'AUTHORITY["EPSG","4326"]],PROJECTION["Lambert_Conformal_Conic_2SP"],PARAMETER["standard_parallel_1",31.84],'
    'PARAMETER["standard_parallel_2",11.16],PARAMETER["latitude_of_origin",0],PARAMETER["central_meridian",82.5],'
    'PARAMETER["false_easting",0],PARAMETER["false_northing",0],UNIT["METER",1]]\r\n'
    "CoordinateSystemName1=Lambert Conformal Conic Projection for India, Meter\r\n"
)

F1 = "RVSD-11KV-000001 - FEEDER ONE"
F2 = "HLTP-11KV-000002_ALPHA"


def _node(nid: str, network: str | None, x: float, y: float) -> dict[str, Any]:
    return {"NodeId": nid, "NetworkId": network, "X": x, "Y": y}


def _sd(number: str, dtype: int, network: str, section: str, location: int = 0) -> dict[str, Any]:
    return {
        "DeviceNumber": number,
        "DeviceType": dtype,
        "NetworkId": network,
        "SectionId": section,
        "Location": location,
    }


NETWORK_TABLES: dict[str, list[dict[str, Any]]] = {
    "CYMDBPARAMETERS": [{"ID": "CoordinateSystem", "ValueStr": LCC_WKT}],
    "CYMNETWORK": [
        {"NetworkId": F1, "Group1": "RIVERSIDE GRID", "Group2": "11KV", "Group3": "HILLTOP"},
        {"NetworkId": F2, "Group1": "HILLTOP GRID SSTN", "Group2": "11kV", "Group3": "HILLTOP"},
    ],
    "CYMHEADNODE": [{"NetworkId": F1, "NodeId": "N0"}, {"NetworkId": F2, "NodeId": "M0"}],
    "CYMSOURCE": [
        {
            "DeviceNumber": "SRC-1",
            "NodeId": "N0",
            "NetworkId": F1,
            "EquipmentId": "RIVERSIDE GRID_11KV",
            "OperatingVoltageA": 6.350853,
            "OperatingVoltageB": 6.350853,
            "OperatingVoltageC": 6.350853,
        },
        {"DeviceNumber": "SRC-2", "NodeId": "M0", "NetworkId": F2, "EquipmentId": "RIVERSIDE GRID_11KV"},
    ],
    "CYMEQUIVALENTSOURCE": [
        {
            "NodeId": "N0",
            "KVLL": 11.0,
            "FirstLevelR1": 0.04,
            "FirstLevelX1": 0.24,
            "FirstLevelR0": 0.07,
            "FirstLevelX0": 0.23,
        },
    ],
    "CYMNODE": [
        _node("N0", F1, -505310.0, 3191090.0),
        _node("N1", F1, -505300.0, 3191100.0),
        _node("N2", F1, -505298.0, 3191100.0),
        _node("N3", F1, -505250.0, 3191150.0),
        _node("N4", F1, -505249.0, 3191151.0),
        _node("NT", None, -505200.0, 3191200.0),
        _node("M0", F2, -505100.0, 3191300.0),
        _node("AAA1ADMINISTRATOR", F2, 0.0, 0.0),
    ],
    "CYMNODEINTER": [{"NodeId": "NT", "NetworkId": F1}, {"NodeId": "NT", "NetworkId": F2}],
    "CYMSECTION": [
        {"SectionId": "S1", "NetworkId": F1, "FromNodeId": "N0", "ToNodeId": "N1", "Phase": 7},
        {"SectionId": "S2", "NetworkId": F1, "FromNodeId": "N1", "ToNodeId": "N2", "Phase": 7},
        {"SectionId": "S3", "NetworkId": F1, "FromNodeId": "N2", "ToNodeId": "N3", "Phase": 1},
        {"SectionId": "S4", "NetworkId": F1, "FromNodeId": "N3", "ToNodeId": "N4", "Phase": 1},
        {"SectionId": "S5", "NetworkId": F1, "FromNodeId": "N1", "ToNodeId": "NT", "Phase": 7},
        {"SectionId": "T1", "NetworkId": F2, "FromNodeId": "M0", "ToNodeId": "NT", "Phase": 7},
        {"SectionId": "T2", "NetworkId": F2, "FromNodeId": "M0", "ToNodeId": "AAA1ADMINISTRATOR", "Phase": 7},
    ],
    "CYMINTERMEDIATEPOINT": [
        {"SectionId": "S1", "NetworkId": F1, "PointIndex": 1, "X": -505310.0, "Y": 3191090.0},
        {"SectionId": "S1", "NetworkId": F1, "X": -505330.0, "Y": 3191070.0},
    ],
    "CYMSECTIONDEVICE": [
        _sd("CB-1", 8, F1, "S1", 1),
        _sd("S1", 1, F1, "S1"),
        _sd("BB-2", 2, F1, "S2"),
        _sd("SW-2", 13, F1, "S2", 1),
        _sd("S3", 1, F1, "S3"),
        _sd("FU-3", 14, F1, "S3", 1),
        _sd("DT-3", 5, F1, "S3", 2),
        _sd("LD-4", 20, F1, "S4"),
        _sd("BB-5", 2, F1, "S5"),
        _sd("SW-5", 13, F1, "S5", 2),
        _sd("T1", 1, F2, "T1"),
        _sd("T2", 1, F2, "T2"),
        _sd("X-9", 99, F2, "T2"),
    ],
    "CYMUNDERGROUNDLINE": [
        {
            "DeviceNumber": "S1",
            "NetworkId": F1,
            "CableId": "11KV_3P_300_AL_XLPE",
            "Length": 120.5,
            "NumberOfCableInParallel": 1,
        },
        {"DeviceNumber": "S3", "NetworkId": F1, "CableId": "6.35KV_1P_1C X 95 SQ.MM", "Length": 35.0},
        {"DeviceNumber": "T1", "NetworkId": F2, "CableId": "11KV_3P_300_AL_XLPE", "Length": 80.0},
        {"DeviceNumber": "T2", "NetworkId": F2, "CableId": "NA", "Length": 5.0},
    ],
    "CYMOVERHEADLINE": [
        {"DeviceNumber": "BB-2", "NetworkId": F1, "LineId": "11KV_BUSBAR_AL", "Length": 2.0},
        {"DeviceNumber": "BB-5", "NetworkId": F1, "LineId": "11KV_BUSBAR_AL", "Length": 1.5},
    ],
    "CYMBREAKER": [
        {
            "DeviceNumber": "CB-1",
            "NetworkId": F1,
            "EquipmentId": "11KV_3P_1250A",
            "ClosedPhase": 7,
            "NormalStatus": 1,
            "NormalFeedingNodeId": "N0",
        }
    ],
    "CYMSWITCH": [
        {
            "DeviceNumber": "SW-2",
            "NetworkId": F1,
            "EquipmentId": "11KV_3P_400A",
            "ClosedPhase": 7,
            "NormalStatus": 1,
        },
        {
            "DeviceNumber": "SW-5",
            "NetworkId": F1,
            "EquipmentId": "11KV_3P_400A",
            "ClosedPhase": 0,
            "NormalStatus": 1,
        },
    ],
    "CYMFUSE": [{"DeviceNumber": "FU-3", "NetworkId": F1, "EquipmentId": "11KV_3P_10A", "ClosedPhase": 1}],
    "CYMTRANSFORMER": [
        {
            "DeviceNumber": "DT-3",
            "DeviceType": 5,
            "NetworkId": F1,
            "EquipmentId": "1P_6.35/0.24KV_25KVA",
            "PrimaryTapSettingPercent": 100.0,
        }
    ],
    "CYMLOAD": [{"DeviceNumber": "LD-4", "DeviceType": 20, "NetworkId": F1}],
    "CYMCUSTOMERLOAD": [
        {
            "DeviceNumber": "LD-4",
            "NetworkId": F1,
            "CustomerNumber": "C-1",
            "ConsumerClassId": "MIX",
            "LoadValueType": 1,
            "LoadValue1": 12.5,
            "LoadValue2": 98.0,
            "Phase": 1,
            "LoadYear": 2019,
        },
        {
            "DeviceNumber": "LD-4",
            "NetworkId": F1,
            "CustomerNumber": "C-2",
            "ConsumerClassId": "Domestic",
            "LoadValueType": 2,
            "LoadValue1": 9.0,
            "LoadValue2": 0.0,
            "Phase": 1,
        },
    ],
    "CYMDEVICETAG": [{"DeviceNumber": "DT-3", "DeviceType": 5, "NetworkId": F1, "TagText": "TRF-1:SCHOOL"}],
}
