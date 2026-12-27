"""Code tables of the BDGD (ANEEL, *Dicionário de Dados ANEEL do SIG-R*, Annex II).

Only the codes the importer reads. A code that is missing here is reported by the importer, never guessed.
"""

from __future__ import annotations

from gridwright.domain.enums import DeviceType, Phase

# TTEN: voltage, kV
VOLTAGE_KV: dict[str, float] = {
    "1": 0.11, "2": 0.115, "3": 0.12, "4": 0.121, "5": 0.125, "6": 0.127, "7": 0.208, "8": 0.216, "9": 0.2165,
    "10": 0.22, "11": 0.23, "12": 0.231, "13": 0.24, "14": 0.254, "15": 0.38, "16": 0.4, "17": 0.44, "18": 0.48,
    "19": 0.5, "20": 0.6, "21": 0.75, "22": 1.0, "23": 2.3, "24": 3.2, "25": 3.6, "26": 3.785, "27": 3.8,
    "28": 3.848, "29": 3.985, "30": 4.16, "31": 4.2, "32": 4.207, "33": 4.368, "34": 4.56, "35": 5.0, "36": 6.0,
    "37": 6.6, "38": 6.93, "39": 7.96, "40": 8.67, "41": 11.4, "42": 11.9, "43": 12.0, "44": 12.6, "45": 12.7,
    "46": 13.2, "47": 13.337, "48": 13.53, "49": 13.8, "50": 13.86, "51": 14.14, "52": 14.19, "53": 14.4,
    "54": 14.835, "55": 15.0, "56": 15.2, "57": 19.053, "58": 19.919, "59": 21.0, "60": 21.5, "61": 22.0,
    "62": 23.0, "63": 23.1, "64": 23.827, "65": 24.0, "66": 24.2, "67": 25.0, "68": 25.8, "69": 27.0, "70": 30.0,
    "71": 33.0, "72": 34.5, "73": 36.0, "74": 38.0, "75": 40.0, "76": 44.0, "77": 45.0, "78": 45.4, "79": 48.0,
    "80": 60.0, "81": 66.0, "82": 69.0, "83": 72.5, "84": 88.0, "85": 88.2, "86": 92.0, "87": 100.0, "88": 120.0,
    "89": 121.0, "90": 123.0, "91": 131.6, "92": 131.63, "93": 131.635, "94": 138.0, "95": 145.0, "96": 230.0,
    "97": 345.0, "98": 500.0, "99": 750.0, "100": 1000.0, "101": 245.0, "102": 550.0, "103": 11.0, "104": 11.5,
    "105": 13.0, "106": 20.0, "107": 68.0, "108": 85.0, "109": 440.0,
}  # fmt: skip

# TPOTAPRT: transformer rating, kVA (the codes from 1 to 100 MVA are used for power transformers)
APPARENT_POWER_KVA: dict[str, float] = {
    "1": 3, "2": 5, "3": 10, "4": 15, "5": 20, "6": 22.5, "7": 25, "8": 30, "9": 35, "10": 37.5, "11": 38.1,
    "12": 40, "13": 45, "14": 50, "15": 60, "16": 75, "17": 76.2, "18": 88, "19": 100, "20": 112.5, "21": 114.3,
    "22": 120, "23": 138, "24": 150, "25": 167, "26": 175, "27": 180, "28": 200, "29": 207, "30": 225, "31": 250,
    "32": 276, "33": 288, "34": 300, "35": 332, "36": 333, "37": 400, "38": 414, "39": 432, "40": 500, "41": 509,
    "42": 667, "43": 750, "44": 833, "45": 1000, "46": 1250, "47": 1300, "48": 1500, "49": 1750, "50": 2000,
    "51": 2250, "52": 2300, "53": 2400, "54": 2500, "55": 2750, "56": 2900, "57": 3000, "58": 3125, "59": 3300,
    "60": 3750, "61": 4000, "62": 4200, "63": 4500, "64": 5000, "65": 6250, "66": 6500, "67": 7000, "68": 7500,
    "69": 7800, "70": 8000, "71": 9000, "72": 9375, "73": 9600, "74": 10000, "75": 12000, "76": 12500,
    "77": 13300, "78": 15000, "79": 16000, "80": 18000, "81": 18750, "82": 20000, "83": 25000, "84": 26000,
    "85": 26600, "86": 28000, "87": 30000, "88": 32000, "89": 33000, "90": 33300, "91": 40000, "92": 45000,
    "93": 50000, "94": 60000, "95": 67000, "96": 75000, "97": 80000, "98": 83000, "99": 85000, "100": 90000,
    "101": 100000,
}  # fmt: skip

# TPOTRTV: capacitor bank rating, kvar
REACTIVE_POWER_KVAR: dict[str, float] = {
    "1": 45, "2": 75, "3": 100, "4": 150, "5": 200, "6": 300, "7": 400, "8": 450, "9": 500, "10": 600, "11": 900,
    "12": 1200, "13": 1512, "14": 1800, "15": 2016, "16": 2400, "17": 3000, "18": 3600, "19": 4800, "20": 5400,
    "21": 6000, "22": 7200, "23": 8400, "24": 9000, "25": 10500, "26": 14000, "27": 15000, "28": 30000,
    "29": 4500, "30": 10000, "31": 18000, "32": 21000, "33": 36000,
}  # fmt: skip

# TCOR: rated current, A
CURRENT_A: dict[str, float] = {
    "1": 25, "2": 40, "3": 50, "4": 56, "5": 60, "6": 70, "7": 71.6, "8": 75, "9": 78.7, "10": 80, "11": 87.5,
    "12": 100, "13": 112, "14": 125, "15": 125.5, "16": 150, "17": 160, "18": 200, "19": 209, "20": 209.2,
    "21": 219, "22": 250, "23": 280, "24": 300, "25": 320, "26": 328, "27": 400, "28": 420, "29": 438, "30": 440,
    "31": 450, "32": 500, "33": 560, "34": 600, "35": 630, "36": 800, "37": 850, "38": 875, "39": 1200,
    "40": 1250, "41": 1300, "42": 1600, "43": 1700, "44": 1800, "45": 1875, "46": 2000, "47": 2100, "48": 2400,
    "49": 2500, "50": 3000, "51": 3150, "52": 3500,
}  # fmt: skip

# TUNI: type of switching unit -> (platform device type, CIM class, label used in equipment ids)
SWITCH_UNIT: dict[str, tuple[DeviceType, str, str]] = {
    "15": (DeviceType.SWITCH, "Jumper", "JUMPER"),
    "16": (DeviceType.SWITCH, "LoadBreakSwitch", "GAS_SWITCH"),
    "17": (DeviceType.SWITCH, "LoadBreakSwitch", "OIL_SWITCH"),
    "18": (DeviceType.SWITCH, "LoadBreakSwitch", "TRANSFER_SWITCH"),
    "19": (DeviceType.SWITCH, "Disconnector", "KNIFE_SWITCH"),
    "20": (DeviceType.SWITCH, "LoadBreakSwitch", "LOAD_BREAK_SWITCH"),
    "21": (DeviceType.SWITCH, "LoadBreakSwitch", "LOAD_BREAK_SWITCH_1P"),
    "22": (DeviceType.FUSE, "Fuse", "FUSE"),
    "23": (DeviceType.FUSE, "Fuse", "FUSE"),
    "24": (DeviceType.FUSE, "Fuse", "FUSE"),
    "25": (DeviceType.FUSE, "Fuse", "FUSE"),
    "26": (DeviceType.FUSE, "Fuse", "FUSE"),
    "27": (DeviceType.FUSE, "Fuse", "FUSE"),
    "28": (DeviceType.SWITCH, "LoadBreakSwitch", "MOTOR_SWITCH"),
    "29": (DeviceType.BREAKER, "Breaker", "BREAKER"),
    "30": (DeviceType.BREAKER, "Breaker", "BREAKER"),
    "31": (DeviceType.SWITCH, "Disconnector", "ISOLATING_BLADE"),
    "32": (DeviceType.RECLOSER, "Recloser", "RECLOSER"),
    "33": (DeviceType.SWITCH, "Disconnector", "DISCONNECTOR"),
    "34": (DeviceType.SWITCH, "Disconnector", "DISCONNECTOR"),
    "35": (DeviceType.SECTIONALIZER, "Sectionaliser", "SECTIONALIZER"),
    "36": (DeviceType.SECTIONALIZER, "Sectionaliser", "SECTIONALIZER_1P"),
    "46": (DeviceType.FUSE, "Fuse", "FUSE"),
    "47": (DeviceType.SWITCH, "Disconnector", "DISCONNECTOR_EARTHED"),
    "49": (DeviceType.SWITCH, "LoadBreakSwitch", "TANDEM_SWITCH"),
    "53": (DeviceType.BREAKER, "Breaker", "BREAKER_SF6"),
}

# TLIG: winding connection -> (HV connection, LV connection, vector group)
WINDINGS: dict[str, tuple[str, str, str]] = {
    "1": ("Y", "YG", "Yyn"),
    "2": ("D", "YG", "Dyn"),
    "4": ("YG", "YG", "YNyn"),
    "7": ("D", "D", "Dd"),
    "8": ("YG", "YG", "Ii"),  # phase to neutral
    "9": ("D", "YG", "Ii"),  # phase to phase
    "11": ("Y", "D", "Yd"),
}

# TESTALT: height of the pole or tower, m
_HEIGHTS = (
    "4.3 4.5 5 6 7 7.5 8 8.5 9 10 10.5 11 12 13 14 15 16 17 17.5 18 19 20 20.5 21 21.5 22 23 23.5 24 24.6 25 26 "
    "26.6 27 27.6 27.7 28 28.6 28.7 29 29.6 29.7 30 30.2 31 32 33 34 35 36 37 38 39 40 42 43 44"
)
HEIGHT_M: dict[str, float] = {str(i): float(h) for i, h in enumerate(_HEIGHTS.split(), start=1)}

# TESTESF: rated top load, daN (codes 66 to 69 are wood classes without a figure)
STRENGTH_DAN: dict[str, float] = {
    "1": 50, "2": 75, "3": 90, "4": 100, "5": 150, "6": 200, "7": 300, "8": 400, "9": 450, "10": 500, "11": 600,
    "12": 700, "13": 750, "14": 800, "15": 850, "16": 900, "17": 950, "18": 1000, "19": 1050, "20": 1100,
    "28": 1500, "34": 1800, "35": 2000, "36": 2400, "37": 2500, "62": 5000, "63": 5100, "64": 5600, "65": 5700,
    "72": 250, "73": 1900, "74": 2100, "75": 2200, "76": 2300,
}  # fmt: skip

STRUCTURE_SHAPE: dict[str, str] = {
    "AT": "self_supporting", "CA": "cabin", "CI": "circular", "CP": "counter_pole", "DT": "double_t",
    "ES": "guyed", "H": "h_frame", "OR": "ornamental", "QU": "square", "RE": "rectangular", "ST": "hexagonal",
    "TO": "lattice", "TU": "tubular",
}  # fmt: skip
STRUCTURE_MATERIAL: dict[str, str] = {
    "AC": "steel", "CA": "mixed", "CO": "concrete", "CL": "light_concrete", "EC": "composite", "FE": "iron",
    "CQ": "wood", "ME": "wood", "MQ": "wood", "MT": "metal", "AV": "masonry",
}  # fmt: skip
STRUCTURE_KIND: dict[str, str] = {
    "POS": "pole", "TOR": "tower", "PSU": "underground", "CXP": "underground", "FLT": "line_joint",
    "PSE": "platform",
}  # fmt: skip

LAMP_TYPE: dict[str, str] = {
    "1": "led", "2": "induction", "3": "compact_fluorescent", "4": "halogen", "5": "incandescent", "6": "mixed",
    "7": "metal_halide", "8": "mercury", "9": "sodium",
}  # fmt: skip
TRANSFORMER_MOUNTING: dict[str, str] = {
    "CB": "cabin", "E": "h_frame", "PT": "pole", "PL": "platform", "CT": "vault", "PD": "pedestal",
    "Q": "kiosk", "CC": "cubicle", "CH": "ground",
}  # fmt: skip

# TCABOBIT: conductor size. AWG/MCM sizes are kept as written; mm2 sizes as numbers.
SIZE_AWG: dict[str, str] = {
    "1": "1AWG", "2": "2AWG", "3": "4AWG", "66": "5AWG", "4": "6AWG", "5": "8AWG", "6": "10AWG", "7": "12AWG",
    "11": "1/0AWG", "12": "2/0AWG", "13": "3/0AWG", "14": "4/0AWG", "43": "101.8MCM", "44": "134.6MCM",
    "123": "176.9MCM", "45": "250MCM", "46": "266.8MCM", "47": "300MCM", "48": "312.8MCM", "49": "336.4MCM",
    "50": "394.5MCM", "51": "397.5MCM", "147": "426.3MCM", "52": "465.4MCM", "53": "447MCM", "54": "477MCM",
    "55": "477.7MCM", "56": "500MCM", "57": "556.5MCM", "145": "559.5MCM", "67": "600MCM", "58": "636MCM",
    "146": "652.4MCM", "59": "715.5MCM", "143": "740.8MCM", "68": "750MCM", "60": "795MCM", "61": "900MCM",
    "144": "927.2MCM", "62": "954MCM", "63": "1113MCM", "64": "1272MCM", "65": "2000MCM", "124": "2250MCM",
}  # fmt: skip
SIZE_MM2: dict[str, float] = {
    "140": 1.09, "16": 1.5, "17": 2.25, "18": 2.5, "19": 3.09, "150": 3.26, "20": 4, "125": 4.5, "120": 4.87,
    "141": 5, "21": 6, "148": 6.4, "22": 7.5, "121": 8, "23": 9.53, "24": 10, "137": 10.4, "69": 11.9, "25": 16,
    "26": 25, "27": 26, "28": 30, "29": 35, "30": 50, "139": 63, "31": 70, "32": 95, "149": 106, "33": 120,
    "34": 150, "138": 160, "35": 170, "36": 185, "70": 200, "37": 240, "126": 253, "38": 300, "151": 315,
    "127": 380, "39": 400, "71": 434, "72": 450, "40": 500, "128": 507, "41": 630, "122": 750, "42": 800,
    "136": 914, "74": 1000, "129": 1600, "130": 2000, "135": 2500,
}  # fmt: skip
CONDUCTOR_MATERIAL: dict[str, str] = {"5": "AL", "6": "ACSR", "9": "AAAC", "10": "CU"}
CONDUCTOR_GEOMETRY: dict[str, str] = {
    "1": "compact", "2": "concentric", "3": "horizontal", "4": "multiplex", "5": "underground", "6": "triangular",
    "7": "vertical", "10": "substation",
}  # fmt: skip
CONDUCTOR_INSULATION: dict[str, tuple[str, str]] = {  # -> (label in ids, insulation)
    "12": ("BARE", "bare"),
    "14": ("COVERED", "PVC cover"),
    "15": ("COVERED", "EPR cover"),
    "17": ("COVERED", "XLPE cover"),
    "7": ("INSULATED", "EPR"),
    "9": ("INSULATED", "PVC"),
    "10": ("INSULATED", "XLPE"),
}

# First letters of TIP_CC (load class of the class curves) -> platform consumer class
CONSUMER_CLASS: tuple[tuple[str, str], ...] = (
    ("RES", "RESIDENTIAL"),
    ("COM", "COMMERCIAL"),
    ("IND", "INDUSTRIAL"),
    ("RUR", "RURAL"),
    ("SP", "PUBLIC_SERVICE"),
    ("PP", "PUBLIC_SERVICE"),
    ("AS", "PUBLIC_SERVICE"),
    ("CPR", "PUBLIC_SERVICE"),
    ("IP", "STREET_LIGHTING"),
    ("MT", "MV_CUSTOMER"),
    ("AT", "HV_CUSTOMER"),
)


def text(value: object) -> str:
    """A code as text: trimmed, and without the ``.0`` a numeric column adds."""
    if value is None:
        return ""
    s = str(value).strip()
    if s.lower() in ("nan", "none"):
        return ""
    return s[:-2] if s.endswith(".0") else s


def phase(code: object) -> Phase:
    """TFASCON: the phase conductors of a connection (neutral and centre taps are not phases)."""
    return Phase.from_conductors(frozenset(text(code).upper()) & frozenset("ABC"))


def consumer_class(tip_cc: object) -> str:
    code = text(tip_cc).upper()
    return next((name for prefix, name in CONSUMER_CLASS if code.startswith(prefix)), "OTHER")
