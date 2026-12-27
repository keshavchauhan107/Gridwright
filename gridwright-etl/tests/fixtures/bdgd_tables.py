"""A small made-up BDGD: Riverside (RVS) with two feeders, and Lakeside (LKE) at the far end of a 138 kV line.

::

    138 kV bus - TR1 - 13.8 kV bus -+- RV01_CB - RV01_KS - EX1 = P1 ==(2 circuits)== P2 -[recloser]- P3 - P4 -/ - P6
                                    |                                                          |     |
                                    |                                                      (fuse) P5 (T1), P5 = P4 loop
                                    +- RV02_CB - EX2 - P8 (T3) - P6

The fuse of T1 is written the way real files do it: the trunk P3-P4 on the fused side of the pole, T1's own lateral on
the unfused side.
"""

from __future__ import annotations

from typing import Any

from gridwright_etl.gis import TableSource

LON, LAT = -48.10, -15.80
MONTHS = [f"ENE_{m:02d}" for m in range(1, 13)]
KV_138, KV_13_8, V_380 = "94", "49", "15"
CABLE, WIRE, TWIST = "C1", "W1", "Q1"


def at(east: float, north: float = 0.0) -> tuple[float, float]:
    """A point ``east`` and ``north`` poles away; poles are about 43 m apart."""
    return (round(LON + east * 0.0004, 7), round(LAT + north * 0.0004, 7))


PLACES = {
    "P1": at(1), "P2": at(2), "P3": at(3), "P4": at(4), "P5": at(3, 1), "P6": at(5), "P7": at(3, 2), "P8": at(5, 2),
    "TW1": at(-1), "TW2": at(-20), "TW3": at(-40),
}  # fmt: skip


def _square(centre: tuple[float, float], half: float = 0.0004) -> list[tuple[float, float]]:
    x, y = centre
    return [(x - half, y - half), (x + half, y - half), (x + half, y + half), (x - half, y + half)]


def _line(
    ident: str, circuit: str, a: str, b: str, *, pac: tuple[str, str] | None = None, **extra: Any
) -> dict[str, Any]:
    pac = pac or (f"RVS_{circuit}_{a}", f"RVS_{circuit}_{b}")
    return {
        "COD_ID": ident, "CTMT": circuit, "SUB": "RVS", "PAC_1": pac[0], "PAC_2": pac[1], "PN_CON_1": a, "PN_CON_2": b,
        "FAS_CON": "ABC", "TIP_CND": WIRE, "TIP_INST": "RD_AER_URB", "ARE_LOC": "UB", "COMP": 43.0,
        "DESCR": "", "geometry": [PLACES[a], PLACES[b]], **extra,
    }  # fmt: skip


def _switch(
    ident: str, circuit: str, kind: str, a: str, b: str, place: tuple[float, float], **extra: Any
) -> dict[str, Any]:
    return {
        "COD_ID": ident, "CTMT": circuit, "SUB": "RVS", "PAC_1": a, "PAC_2": b, "TIP_UNID": kind, "FAS_CON": "ABC",
        "P_N_OPE": "F", "CAP_ELO": "0", "COR_NOM": "27", "TLCD": 0, "SIT_ATIV": "AT", "geometry": [place], **extra,
    }  # fmt: skip


def _transformer(ident: str, circuit: str, pole: str, kva: float, **extra: Any) -> dict[str, Any]:
    return {
        "COD_ID": ident, "CTMT": circuit, "SUB": "RVS", "PAC_1": f"RVS_{circuit}_{pole}", "PAC_2": f"{ident}_{pole}",
        "FAS_CON_P": "ABC", "POT_NOM": kva, "TEN_LIN_SE": 0.38, "PER_FER": 255.0, "PER_TOT": 1260.0, "CAP_ELO": "",
        "CAP_CHA": "12", "TAP": 1.0, "POSTO": "PT", "POS": "PD", "MRT": 0, "SIT_ATIV": "AT", "geometry": [PLACES[pole]],
        **extra,
    }  # fmt: skip


def _customer(circuit: str, transformer: str, phase: str, kwh: float, **extra: Any) -> dict[str, Any]:
    return {
        "COD_ID": "secret-registration", "CTMT": circuit, "SUB": "RVS", "UNI_TR_MT": transformer, "RAMAL": "", "PAC": "",
        "FAS_CON": phase, "SIT_ATIV": "AT", "TIP_CC": "RES-1", "CLAS_SUB": "RE1", **dict.fromkeys(MONTHS, kwh), **extra,
    }  # fmt: skip


def _curve(day: str) -> dict[str, Any]:
    """Flat, with an evening peak from 19:00 to 20:00 that is highest on working days."""
    top = {"DU": 4.0, "SA": 3.0, "DO": 2.0}[day]
    return {
        "COD_ID": "RES-1", "TIP_DIA": day, **{f"POT_{q:02d}": top if 77 <= q <= 80 else 1.0 for q in range(1, 97)},
    }  # fmt: skip


def _segcon(ident: str, size: str, r1: float, amps: float, cover: str, neutral: str = "0") -> dict[str, Any]:
    return {
        "COD_ID": ident, "BIT_FAS_1": size, "BIT_NEU": neutral, "MAT_FAS_1": "5", "ISO_FAS_1": cover, "CND_FAS": 1,
        "R1": r1, "X1": 0.3, "CNOM": amps, "CMAX": amps, "GEOM_CAB": "3", "DESCR": f"wire {ident}",
        "BIT_FAS_2": size, "BIT_FAS_3": size,
    }  # fmt: skip


def _pole(ident: str) -> dict[str, Any]:
    tower = ident.startswith("TW")
    return {
        "COD_ID": ident, "TIP_PN": "TOR" if tower else "POS", "ALT": "30" if tower else "13", "MAT": "AC" if tower else "CO",
        "ESTR": "TO" if tower else "DT", "ESF": "8", "TIP_INST": "", "geometry": [PLACES[ident]],
    }  # fmt: skip


def layers() -> dict[str, list[dict[str, Any]]]:
    station = at(0)
    bus = "RVS_BA1138KV"  # how the switches spell the 13.8 kV bus: the text of the 138 kV one
    p2, p3 = "RVS_RV01_P2", "RVS_RV01_P3"
    return {
        "BASE": [{"DIST": 9999, "DAT_FNL": "31/12/2025"}],
        "SUB": [
            {"COD_ID": "RVS", "NOME": "SE RIVERSIDE", "geometry": _square(station)},
            {"COD_ID": "LKE", "NOME": "SE 04", "geometry": _square(PLACES["TW3"])},
        ],
        "CONJ": [
            {"COD_ID": 1, "NOME": "East side", "geometry": _square(station, 0.004)},
            {"COD_ID": 2, "NOME": "West side", "geometry": _square(PLACES["TW3"], 0.004)},
        ],
        "SEGCON": [
            _segcon(CABLE, "36", 0.21, 400, "10"),
            _segcon(WIRE, "14", 0.31, 340, "12"),
            _segcon(TWIST, "25", 2.18, 76, "10", neutral="25"),
        ],
        "PONNOT": [_pole(p) for p in PLACES],
        "CTMT": [
            {"COD_ID": c, "NOME": n, "SUB": "RVS", "PAC_INI": e, "TEN_NOM": KV_13_8, "TEN_OPE": 1.02, "UNI_TR_AT": "TR1_RVS"}
            for c, n, e in (("RV01", "Elm Grove", "RVS_RV01_P1"), ("RV02", "Oak Park", "RVS_RV02_P8"))
        ],
        "BAR": [
            {"COD_ID": "BAR_HV", "SUB": "RVS", "PAC": "RVS_BA1138KV", "TEN_NOM": KV_138},
            {"COD_ID": "BAR_MV", "SUB": "RVS", "PAC": "RVS_BA113.8KV", "TEN_NOM": KV_13_8},
        ],
        "BAY": [{"COD_ID": "BAY_1", "SUB": "RVS", "DESCR": "Line bay", "SUB_GRP": "A2"}],
        "UNSEAT": [_switch("HV_KS", "", "33", "RVS_BA1138KV", "RVS_TR1_HV", station)],
        "UNSEMT": [
            _switch("RV01_CB", "RV01", "29", bus, "RVS_CB1", station, COR_NOM="40"),
            _switch("RV01_KS", "RV01", "33", "RVS_CB1", "RVS_RV01_P1", station),
            _switch("RV02_CB", "RV02", "29", bus, "RVS_RV02_P8", station, COR_NOM="40"),
            _switch("RC1", "RV01", "32", p2, f"{p2}_S", PLACES["P2"]),
            _switch("RC1_A", "RV01", "19", p2, f"{p2}_S", PLACES["P2"]),
            _switch("RC1_B", "RV01", "19", p2, f"{p2}_S", PLACES["P2"]),
            _switch("T1_DP_7", "RV01", "22", p3, f"{p3}_S", PLACES["P3"], CAP_ELO="6K", COR_NOM="12"),
            _switch("TIE1", "RV01", "19", "RVS_RV01_P6", "RVS_RV01_P6_S", PLACES["P6"], P_N_OPE="A"),
            _switch("OLD", "RV01", "19", p2, p3, PLACES["P2"], SIT_ATIV="DS"),
        ],
        "SSDMT": [
            _line("L1", "RV01", "P1", "P2"),
            _line("L1B", "RV01", "P1", "P2"),
            _line("L2", "RV01", "P2", "P3", pac=(f"{p2}_S", p3), TIP_CND=CABLE, TIP_INST="RD_SUBT"),
            _line("L3", "RV01", "P3", "P4", pac=(f"{p3}_S", "RVS_RV01_P4")),
            _line("L4", "RV01", "P3", "P5"),
            _line("L5", "RV01", "P4", "P6"),
            _line("L6", "RV01", "P5", "P4", COMP=50_000.0),
            _line("M1", "RV02", "P8", "P6"),
        ],
        "UNTRMT": [
            _transformer("T1", "RV01", "P5", 75),
            _transformer("T2", "RV01", "P4", 10, FAS_CON_P="B", CAP_ELO="2H", TEN_LIN_SE=0.44),
            _transformer("T3", "RV02", "P8", 45),
        ],
        "EQTRMT": [
            {"UNI_TR_MT": "T1", "LIG": "2", "TEN_SEC": V_380, "R": 1.42, "XHL": 3.2},
            {"UNI_TR_MT": "T2", "LIG": "8", "TEN_SEC": "17", "R": 1.5, "XHL": 2.0},
        ],
        "UNCRMT": [
            {"COD_ID": "CAP1", "SUB": "RVS", "CTMT": "RV01", "PAC_1": "RVS_RV01_P4", "PAC_2": "", "FAS_CON": "ABC",
             "POT_NOM": "6", "SIT_ATIV": "AT", "geometry": [PLACES["P4"]]},
        ],
        "SSDBT": [
            {**_line("S1", "RV01", "P5", "P7", pac=("T1_P5", "T1_P7")), "UNI_TR_MT": "T1", "TIP_CND": TWIST, "FAS_CON": "ABCN"},
        ],
        "RAMLIG": [{"COD_ID": "DROP1", "SUB": "RVS", "PAC_1": "T1_P7"}],
        "UCBT_tab": [
            _customer("RV01", "T1", "AN", 300, RAMAL="DROP1"),
            _customer("RV01", "T1", "AN", 300, RAMAL="DROP1"),
            _customer("RV01", "T1", "ABN", 600),
            _customer("RV01", "T1", "AN", 0, SIT_ATIV="DS"),
            _customer("RV02", "T3", "AN", 200),
            _customer("RV02", "T3", "BN", 200),
            _customer("XX99", "T9", "AN", 200),
        ],
        "UCMT_tab": [_customer("RV01", "", "ABC", 5000, PAC="RVS_RV01_P4", CLAS_SUB="IN", TIP_CC="MT-1")],
        "UGBT_tab": [
            {"SUB": "RVS", "CTMT": "RV01", "UNI_TR_MT": "T1", "PAC": "DROP1", "SIT_ATIV": "AT", "POT_INST": 5.0},
        ],
        "PIP": [_customer("RV01", "T1", "ABN", 30, PAC="T1_P7", PN_CON="P7", TIPO_LAMP="1", POT_LAMP=100, TIP_CC="IP-1")],
        "CRVCRG": [_curve(d) for d in ("DU", "SA", "DO")],
        "CTAT": [{"COD_ID": "LT1", "NOME": "Riverside - Lakeside", "TEN_NOM": KV_138}],
        "SSDAT": [
            {**_line(i, "", a, b, pac=(f"LT_{a}", f"LT_{b}")), "CTAT": "LT1"}
            for i, a, b in (("H1", "TW1", "TW2"), ("H2", "TW2", "TW3"))
        ],
        "UNTRAT": [
            {"COD_ID": "TR1_RVS", "SUB": "RVS", "CONJ": 1, "POT_NOM": 20, "POT_F01": 25, "POT_F02": 0, "PER_FER": 0.1,
             "PER_TOT": 0.6, "SIT_ATIV": "AT", "PAC_1": "RVS_TR1_HV", "PAC_2": bus, "geometry": [station]},
            {"COD_ID": "TR9_LKE", "SUB": "LKE", "CONJ": 2, "POT_NOM": 0, "SIT_ATIV": "AT"},
        ],
        "EQTRAT": [{"UNI_TR_AT": "TR1_RVS", "TEN_PRI": KV_138, "TEN_SEC": KV_13_8, "TEN_TER": "0", "LIG": "2"}],
    }  # fmt: skip


def source(**changes: list[dict[str, Any]]) -> TableSource:
    return TableSource({**layers(), **changes}, name="made-up.gdb")
