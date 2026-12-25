"""Parsing and normalisation of CYME identifiers used by this utility."""

from __future__ import annotations

import re
from dataclasses import dataclass

# "RVSD-11KV-013272 - RIVERSIDE-6" or "ASHB-11KV-014619_E-BLOCK ASHBOURNE V"
_NETWORK_ID = re.compile(
    r"^(?P<ss>[A-Z0-9]+)-(?P<kv>\d+(?:\.\d+)?)KV-(?P<num>\d+)\s*(?:-\s+|_|\s+)?(?P<name>.*)$",
    re.IGNORECASE,
)
_SUBSTATION_SUFFIX = re.compile(r"\s+(S/?STN|SSTN|SUBSTATION|S/S)\.?$", re.IGNORECASE)
_NON_CODE = re.compile(r"[^A-Z0-9]+")
_ADMIN_PLACEHOLDER = re.compile(r"^[A-Z]{3,4}\d+ADMINISTRATOR$|^SHUNT~", re.IGNORECASE)
_VOLTAGE = re.compile(r"(\d+(?:\.\d+)?)\s*KV", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ParsedNetworkId:
    substation_code: str
    voltage_kv: float
    number: str
    name: str

    @property
    def feeder_code(self) -> str:
        kv = int(self.voltage_kv) if self.voltage_kv.is_integer() else self.voltage_kv
        return f"{self.substation_code}-{kv}KV-{self.number}"


def parse_network_id(network_id: str) -> ParsedNetworkId | None:
    match = _NETWORK_ID.match(network_id.strip())
    if not match:
        return None
    name = match["name"].strip(" -_") or match["num"]
    return ParsedNetworkId(
        substation_code=match["ss"].upper(),
        voltage_kv=float(match["kv"]),
        number=match["num"],
        name=re.sub(r"\s+", " ", name).upper(),
    )


def to_code(name: str) -> str:
    """Make a stable upper-case code from a display name: 'Hilltop' -> 'HILLTOP'."""
    return _NON_CODE.sub("_", name.upper()).strip("_") or "UNNAMED"


def canonical_substation_name(name: str) -> str:
    """'RIVERSIDE GRID SSTN' and 'RIVERSIDE GRID' are the same substation."""
    return _SUBSTATION_SUFFIX.sub("", re.sub(r"\s+", " ", name.strip().upper()))


def parse_voltage_kv(text: str | None) -> float | None:
    if not text:
        return None
    match = _VOLTAGE.search(text)
    return float(match.group(1)) if match else None


def is_admin_placeholder(identifier: str) -> bool:
    return bool(_ADMIN_PLACEHOLDER.search(identifier))
