"""A finding of the clearance check in words: where it is, how close, what that rests on, and what would help."""

from __future__ import annotations

from typing import Any

Place = dict[str, Any]
ASSUMED = "the assumed pole"  # one that the data does not have


def span(finding: dict[str, Any]) -> str:
    kv, first, last = finding["nominal_kv"], *(_name(end) for end in finding["ends"])
    line = f"{kv:g} kV" if kv else {"lv": "Low voltage", "mv": "Medium voltage"}.get(finding["voltage"], "High voltage")
    between = "two assumed poles" if first == last == ASSUMED else f"{first} and {last}"
    return f"{line}, {finding['span_m']:g} m between {between}"


def distance(finding: dict[str, Any]) -> str:
    away, needed = finding["distance_m"], f"{finding['required_m']:g} m needed"
    if "building_height_m" not in finding:
        return f"{abs(away):g} m {'above' if away >= 0 else 'below'} the ground, {needed}"
    if "above_m" not in finding:
        return f"A building {away:g} m from the middle of the line, {needed}"
    above, needed_above = finding["above_m"], f"{finding['required_above_m']:g} m"
    if away == 0:
        return f"{above:g} m above a roof, {needed_above} needed" if above >= 0 else f"{-above:g} m below a roof"
    if above < 0:
        return f"{away:g} m beside a building, {needed}"
    return f"{away:g} m beside and {above:g} m above a building, {finding['required_m']:g} m or {needed_above} needed"


def doubts(finding: dict[str, Any], usual_building: float) -> list[str]:
    """Why a finding may be none. ``usual_building``: the height of a building about which nothing is known."""
    if "building_height_m" in finding and "above_m" not in finding:
        return []  # beside high voltage no building may stand, however high it is
    found = []
    rise = finding.get("ground_rise_m", 0.0)
    if rise > 0 and finding["distance_m"] + rise >= finding["required_m"]:
        found.append(f"On even ground it would be enough: the elevation model rises {rise:.1f} m between the poles")
    if finding.get("building_height_m") == usual_building:
        found.append(f"{usual_building:g} m is also what a building without a known height counts as")
    unknown = [end for end in finding["ends"] if not end["height_known"]]
    if len(unknown) == 2:
        found.append("The heights of both poles are not in the data")
    elif unknown:
        found.append(f"The height of {_name(unknown[0])} is not in the data")
    return found


def advice(suggestion: dict[str, Any], voltage: str) -> str:
    at: list[Place] = suggestion["at"]
    match suggestion["kind"]:
        case "attach_higher":
            return "Hang it " + _each(at, [f"{p['raise_m']:g} m higher" for p in at])
        case "raise":
            return "Raise the line " + _each(at, [f"by {p['raise_m']:g} m" for p in at])
        case "longer_poles":
            text = _each(at, [f"{p['new_length_m']:g} m instead of {p['length_m']:g} m" for p in at])
            return f"Longer poles: {text}" + (", with the line as high as they allow" if voltage == "lv" else "")
    return "One more pole in the middle of the span"


def _each(at: list[Place], changes: list[str]) -> str:
    """What changes at one or both ends of a span."""
    if len(set(changes)) < len(changes):
        return f"{changes[0]} at both ends"
    return " and ".join(f"{change} at {_name(p['structure'])}" for change, p in zip(changes, at, strict=True))


def _name(structure: Place) -> str:
    return str(structure["id"]) if structure["kind"] == "structure" else ASSUMED
