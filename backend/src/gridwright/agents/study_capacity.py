"""Display the study's first load level without mixing thermal and voltage limits."""

from typing import Any


def current_case(result: dict[str, Any]) -> dict[str, Any]:
    key = "scenario" if "delta" in result else "base"
    return (result.get("capacity") or {}).get(key) or {}


def element_name(ref: str) -> str:
    return ref.split(":", 1)[-1]


def thermal_margin(row: dict[str, Any]) -> str:
    margin = row["margin_pp"]
    direction = "remaining" if margin >= 0 else "over limit"
    return (
        f"{element_name(row['id'])} at {row['loading_pct']:.2f}% "
        f"({row['limit_pct']:g}% limit), {abs(margin):.2f} percentage points {direction}"
    )


def isolation_note(case: dict[str, Any]) -> str:
    nodes = case.get("isolated_nodes") or []
    if not nodes:
        return ""

    def describe(key: str, values: list[str]) -> str:
        count = case.get(f"{key}_count", len(values))
        return ", ".join(values[:5]) + (f" and {count - 5} more" if count > 5 else "")

    parts = ["Isolated from the modeled source: " + describe("isolated_nodes", nodes)]
    boundaries = [
        f"{element_name(b['id'])} on {element_name(b['section_id'])}"
        for b in case.get("open_boundaries", [])[:5]
    ]
    if boundaries:
        parts.append("Open switches: " + describe("open_boundaries", boundaries))
    loads = [f"{item['kva']:g} kVA at {item['node']}" for item in case.get("isolated_loads", [])[:5]]
    if loads:
        parts.append("Connected load: " + describe("isolated_loads", loads))
    parts.append("Isolation alone does not establish an outage")
    return ". ".join(parts) + "."
