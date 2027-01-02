"""Questions about single elements of a study ("which five transformers are closest to their rating"): column names for
the card, the short answer, and the deterministic routing of such questions for the planner without a language model.

The rows come from the study service (``GET /studies/{id}/elements``, gridwright-study ``core/tables.py``).
"""

from __future__ import annotations

import json
import re
from typing import Any

KINDS = ("sections", "transformers", "nodes", "loads", "devices", "laterals")

#: column -> heading; the unit is part of it
LABELS = {
    "id": "Element",
    "label": "Label",
    "lateral": "Lateral",
    "type": "Type",
    "state": "State",
    "node": "Node",
    "section": "Section",
    "customer": "Customer",
    "consumer_class": "Class",
    "conductor": "Conductor",
    "length_m": "Length (m)",
    "length_km": "Length (km)",
    "distance_km": "Distance (km)",
    "kw": "kW",
    "kvar": "kvar",
    "kva": "kVA",
    "pf": "Power factor",
    "current_a": "Current (A)",
    "rating_a": "Rating (A)",
    "rating_kva": "Rating (kVA)",
    "loading_pct": "Loading (%)",
    "max_loading_pct": "Loading (%)",
    "spare_a": "Spare (A)",
    "spare_kva": "Spare (kVA)",
    "losses_kw": "Losses (kW)",
    "drop_pct": "Voltage drop (%)",
    "v_min_pu": "Lowest voltage (pu)",
    "v_max_pu": "Highest voltage (pu)",
    "v_end_pu": "End voltage (pu)",
    "v_secondary_pu": "Secondary voltage (pu)",
    "low_margin_pu": "Room above minimum (pu)",
    "high_margin_pu": "Room below maximum (pu)",
    "unbalance_pct": "Unbalance (%)",
    "load_kw": "Load (kW)",
    "load_below_kw": "Load beyond (kW)",
    "load_points": "Load points",
    "sections": "Sections",
    "before": "Before",
    "change": "Change",
}
#: What the card shows per kind (a table holds six columns); the ranked column always has a place.
CARD = {
    "sections": ("id", "kw", "current_a", "loading_pct", "losses_kw", "drop_pct"),
    "transformers": ("id", "rating_kva", "kva", "pf", "loading_pct", "spare_kva"),
    "nodes": ("id", "v_min_pu", "v_max_pu", "drop_pct", "load_kw", "distance_km"),
    "loads": ("customer", "node", "kw", "kvar", "pf", "v_min_pu"),
    "devices": ("id", "state", "current_a", "rating_a", "loading_pct", "load_below_kw"),
    "laterals": ("id", "type", "kw", "pf", "v_end_pu", "losses_kw"),
}
#: Left out of what the language model reads, unless it asked for named elements.
_BULKY = ("from_node", "to_node", "phases", "conductor", "section", "customer", "high_margin_pu", "kv")
MAX_MODEL_CHARS = 4500
#: Less than this is a branch without load, not power flowing back.
REVERSE_KW = 0.1


def element(row: dict[str, Any]) -> str:
    """How a row is named to a person."""
    ident = str(row["id"])
    if ident.startswith("scenario:"):
        return str(row.get("label") or row.get("customer") or "New connection")
    bare = ident.split(":", 1)[-1] if ident.split(":", 1)[0].islower() else ident
    label = row.get("label")
    return f"{bare} ({label})" if label and label != bare else bare


def card_columns(r: dict[str, Any]) -> list[str]:
    sort = r["sort"]
    if r["case"] == "change":
        return ["id", "before", sort, "change"]
    cols = list(CARD[r["kind"]])
    if sort not in cols:
        cols[-1] = sort
    return cols


def heading(r: dict[str, Any]) -> str:
    what = LABELS.get(r["sort"], r["sort"]).split(" (")[0]
    what = what if what in ("kW", "kvar", "kVA") else what.lower()
    return f"{r['kind'].capitalize()} by {'change in ' if r['case'] == 'change' else ''}{what}"


def for_model(r: dict[str, Any], named: bool = False) -> dict[str, Any]:
    """The query result at a size a tool result may have; ``rows_shown`` tells how many rows are left."""
    drop = () if named else _BULKY
    out = {k: v for k, v in r.items() if k != "rows"}
    rows = [{k: v for k, v in row.items() if k not in drop} for row in r["rows"]]
    while len(rows) > 1 and len(json.dumps(rows, ensure_ascii=False)) > MAX_MODEL_CHARS:
        rows = rows[: max(1, len(rows) * 3 // 4)]
    return {**out, "rows_shown": len(rows), "rows": rows}


def _value(v: Any, unit: str) -> str:
    if v is None:
        return "no value"
    text = f"{v:,.4g}" if isinstance(v, (int, float)) and abs(v) < 1000 else f"{v:,.0f}"
    return f"{text} {unit}".strip()


def answer(r: dict[str, Any]) -> str:
    """One or two sentences; the card holds the table."""
    unit, rows = r.get("unit") or "", r["rows"]
    asked = r.get("asked") or {}
    after = f" after **{r['scenario_name']}**" if r.get("scenario_name") and r["case"] != "base" else ""
    level = "" if r["level"] == 1 else f" at {r['level'] * 100:g} % load"
    where = f"on **{r['feeder']}**{after}{level}"
    what = LABELS.get(r["sort"], r["sort"]).split(" (")[0].lower()
    bounds = [
        f"{text} {_value(asked[key], unit)}"
        for key, text in (("at_least", "at or above"), ("at_most", "at or below"))
        if asked.get(key) is not None
    ]
    if not rows and not r["total"]:
        return f"There are no {r['kind']} on **{r['feeder']}**{after}."
    if r.get("not_found") and not rows:
        return f"No {r['kind'][:-1]} named {', '.join(r['not_found'])} {where}."
    lead = ""
    if r["sort"] == "kw" and asked.get("at_most") == -REVERSE_KW:
        if not rows:
            return f"No {r['kind'][:-1]} {where} carries power back towards the substation."
        lead = f"{r['matched']} of {r['total']} {r['kind']} {where} carry power back towards the substation."
    elif bounds:
        lead = f"{r['matched']} of {r['total']} {r['kind']} {where} have {what} {' and '.join(bounds)}."
        if not rows:
            span, high = r.get("range"), asked.get("at_least") is not None
            if not span:
                return lead
            return f"{lead} The {'highest' if high else 'lowest'} is {_value(span['max' if high else 'min'], unit)}."
    if not rows:
        return f"No {r['kind'][:-1]} {where} fits the question."
    col = "change" if r["case"] == "change" else r["sort"]
    top = ", ".join(f"{element(x)} {_value(x.get(col), unit)}" for x in rows[:3])
    title = heading(r)
    return f"{lead} {title}: {top}." if lead else f"{title} {where}: {top}."


# ---------------------------------------------------------------------------------------------- routing
_KIND = (
    ("laterals", r"\blaterals?\b|\bbranch(?:es)?\b|\bspurs?\b"),
    ("transformers", r"\btransformers?\b|\bdts?\b"),
    ("devices", r"\b(?:breakers?|fuses?|switch(?:es)?|reclosers?|sectionali[sz]ers?)\b"),
    ("sections", r"\b(?:sections?|segments?|lines?|cables?|conductors?)\b"),
    ("loads", r"\b(?:customers?|consumers?)\b"),
    ("nodes", r"\b(?:nodes?|bus|buses|busbars?|supply points?)\b"),
)
_SUPERLATIVE = (
    r"\b(?:which|top|rank|list|how many|any|each|every|all|highest|lowest|most|least|largest|smallest|biggest|longest|"
    r"maximum|minimum|worst|weakest|greatest|closest|heaviest|farthest|furthest|spare|bottlenecks?)\b"
)
_NOT_A_TABLE = (
    r"\bwhat if\b|\bif\b|\bafter\b|\bupgrad\w*|\breinforc\w*|\breplac\w*|\bimprov\w*|\breduc\w*|\bshould\b|"
    r"\bcould\b|\bcan\b|\brecommend\w*|\bsuggest\w*|\bgrowth\b|\bfuture\b|\byears?\b|\bsummer\b|\bwinter\b|"
    r"\bseason\w*|\bemergency\b|\bmonsoon\b|\bdefin\w*|\bexplain\b|\bmeans?\b|\bwhy\b|\bstandards?\b|\brules?\b|"
    r"\bsuits?\b|\bcatalogue\b|\blibrary\b|\bfault\w*|\bshort.?circuit|\bharmonic\w*|\bfeeders\b|\bdaily\b|"
    r"\bwhich feeder\b(?! (?:section|segment|branch|line|cable|lateral))|\bmonth\w*|\bannual\w*|\bcost\w*|"
    r"\b(?:pv|solar|photovoltaic|der|ders|evs?|hosting|batter(?:y|ies)|bess)\b|\bdistributed (?:generation|energy)\b|"
    r"\bbefore\b.*\b(?:limits?|violat\w*|overload\w*)|\bbecom\w*|\bfirst\b|\bneighbou?r\w*"
)
#: Instructions to draw or change something; they reach the planner before the editing commands do.
_COMMAND = (
    r"(?:please\s+|now\s+)?(?:add|create|draw|make|build|design|place|put|insert|connect|extend|delete|remove|move|set|"
    r"change|open|close|switch|turn|rename|assign|attach|shift|transfer|edit|undo|convert|split|join|install)\b"
)
_LIGHT = r"\b(?:light|minimum|low|off.?peak|night)[- ]?(?:load|demand)\b"
_PEAK = r"\b(?:peak|maximum|full|high)[- ]?(?:load|demand)\b"
_HIGH = r"\b(?:highest|maximum|max|over.?voltage|rises?|above|exceed\w*)\b"
_REVERSE = r"\b(?:reverse|backward|upstream)\b.*\b(?:flows?|power)\b|\bflow\w*\s+(?:back|backward|upstream)\b"
_NAMED = re.compile(
    r"\b(?:transformer|dt|node|bus|section|line|cable|breaker|fuse|switch|recloser|lateral|customer)\s+"
    r"(?:no\.?\s*|number\s+)?(-?[A-Za-z0-9][\w:.\-]*\d[\w:.\-]*|[A-Za-z]*\d[\w:.\-]*)",
    re.IGNORECASE,
)
#: "the voltage at N47": an element name without the word for what it is (a feeder code does not match)
_AT_NODE = re.compile(r"\bat\s+([A-Za-z]{1,6}-?\d+[A-Za-z]?)\b(?![-\w])")
_NUMBER = r"(\d+(?:\.\d+)?)\s*(%|percent|per cent|pu|p\.u\.|amps?|a|kva|kw)?(?![\w.])"

_NUMBER_PCT = r"\d+(?:\.\d+)?\s*(?:%|percent\b|per cent\b)"


def _metric(low: str, kind: str | None) -> tuple[str, str, str | None] | None:
    """(kind, column, order) of what the question measures."""
    if re.search(_REVERSE, low):
        return (kind if kind in ("sections", "laterals", "transformers") else "sections"), "kw", "asc"
    if re.search(r"\bvoltage rises?\b", low):
        return "nodes", "v_max_pu", "desc"
    if re.search(r"\b(?:spare|headroom|margins?|remaining|reserve)\b", low):
        if re.search(r"\bvoltages?\b", low):
            return "nodes", "low_margin_pu", None
        if kind in ("sections", "transformers"):
            return kind, "spare_a" if kind == "sections" else "spare_kva", None
        return "sections", "loading_pct", None
    if re.search(r"\bpower factor\b|\bpf\b", low):
        return (kind if kind in ("sections", "transformers", "loads", "laterals") else "laterals"), "pf", None
    if re.search(r"\bvoltage (?:drop|gradient|loss)\b", low):
        return (kind if kind in ("sections", "nodes") else "sections"), "drop_pct", None
    if re.search(r"\bloss(?:es)?\b", low):
        return (kind if kind in ("transformers", "laterals") else "sections"), "losses_kw", None
    if re.search(r"\bvoltages?\b|\bunder.?voltage\b|\bover.?voltage\b|\d\s*pu\b", low):
        if kind in ("laterals", "sections"):
            return kind, "v_end_pu", None
        if kind == "transformers":
            return kind, "v_secondary_pu", None
        if kind == "loads":
            return kind, "v_min_pu", None
        return ("nodes", "v_max_pu", "desc") if re.search(_HIGH, low) else ("nodes", "v_min_pu", None)
    if re.search(r"\breactive\b|\bkvar\b", low):
        return (kind if kind and kind not in ("nodes", "devices") else "sections"), "kvar", None
    if re.search(r"\bcurrents?\b|\bamps?\b|\bamperes?\b", low):
        return (kind if kind == "devices" else "sections"), "current_a", None
    if re.search(
        r"\bload(?:ed|ing)\b|\boverload\w*|\bthermal\b|\butili[sz]\w*|\bstress\w*|\bcongest\w*|\bbottlenecks?\b|"
        r"\bclos\w+ to (?:its |their |the )?(?:capacity|ratings?|limits?)\b", low
    ):  # fmt: skip
        if kind == "laterals":
            return kind, "max_loading_pct", None
        return (kind if kind in ("transformers", "devices") else "sections"), "loading_pct", None
    if re.search(r"\blong(?:est)?\b|\blengths?\b|\bfarthest\b|\bfurthest\b", low):
        column = {"sections": "length_m", "laterals": "length_km"}.get(kind or "", "distance_km")
        return (kind if kind in ("sections", "laterals") else "nodes"), column, None
    if kind in ("sections", "transformers", "devices", "laterals") and re.search(rf"\b{_NUMBER_PCT}", low):
        return kind, "max_loading_pct" if kind == "laterals" else "loading_pct", None
    if kind in ("loads", "laterals", "transformers") and re.search(
        r"\bloads?\b|\bdemand\b|\bkw\b|\bpower\b|\bconsum\w*", low
    ):
        return kind, "kw", None
    if kind == "sections" and re.search(r"\bkw\b|\bpower\b", low):
        return kind, "kw", None
    return None


def _bounds(low: str, column: str) -> dict[str, float]:
    """``at_least`` / ``at_most`` from "above 80 %", "below 0.95", "overloaded", "violate the minimum voltage"."""
    out: dict[str, float] = {}
    for key, words in (
        ("at_least", r"above|over|more than|at least|exceed(?:s|ing)?|greater than|higher than"),
        ("at_most", r"below|under|less than|at most|lower than"),
    ):
        if m := re.search(rf"\b(?:{words})\s+{_NUMBER}", low):
            value = float(m.group(1))
            if column.startswith("v_") and value > 2:  # "below 95 %"
                value /= 100
            out[key] = value
    if out:
        return out
    if column in ("loading_pct", "max_loading_pct") and re.search(
        r"\boverload\w*|\b(?:exceed|violat|over|above)\w*\b.*\b(?:rating|limits?|capacity|thermal)\b", low
    ):
        return {"at_least": 100.0}
    if re.search(r"\bviolat\w*|\bunder.?voltage\b|\bover.?voltage\b|\boutside\b", low):
        if column == "v_max_pu":
            return {"at_least": 1.05}
        if column in ("v_min_pu", "v_end_pu"):
            return {"at_most": 0.95}
    return {}


def intent(text: str, low: str) -> dict[str, Any] | None:
    """Arguments of ``study_table`` for a question about today's elements; None when it is another question."""
    if re.search(_NOT_A_TABLE, low) or re.match(_COMMAND, low.strip()):
        return None
    kind = next((k for k, rx in _KIND if re.search(rx, low)), None)
    at_node = _AT_NODE.search(text)
    if kind is None and at_node and re.search(r"\bvoltages?\b", low):
        return {"kind": "nodes", "sort": "v_min_pu", "ids": [at_node.group(1)]}
    measured = _metric(low, kind)
    if measured is None:
        return None
    named = [m.group(1) for m in _NAMED.finditer(text)]
    if not (named and kind) and not re.search(_SUPERLATIVE, low):
        return None
    if kind is None and not re.search(r"\b(?:where|highest|lowest|maximum|minimum|worst|any)\b", low):
        return None
    table, column, order = measured
    level = 0.1 if re.search(_LIGHT, low) else None
    low = re.sub(rf"{_LIGHT}|{_PEAK}", " ", low)  # "at minimum demand" says when, not which rows
    args: dict[str, Any] = {"kind": table, "sort": column}
    if named and table == kind:
        args["ids"] = named
        return args
    args |= {"at_most": -REVERSE_KW} if re.search(_REVERSE, low) else _bounds(low, column)
    if re.search(r"\b(?:lowest|least|smallest|minimum|shortest)\b", low) and column in (
        "loading_pct", "max_loading_pct", "losses_kw", "current_a", "kw", "kvar", "length_m", "length_km", "drop_pct",
    ):  # fmt: skip
        order = "asc"
    if re.search(r"\b(?:highest|best|most|largest)\b", low) and column in ("pf", "spare_a", "spare_kva"):
        order = "desc"
    if order:
        args["order"] = order
    if count := re.search(
        r"\btop\s+(\d{1,2})\b|\b(\d{1,2})\s+(?:most|highest|lowest|worst|largest|biggest)\b", low
    ):
        args["top"] = int(count.group(1) or count.group(2))
    if level:
        args["level"] = level
    return args


#: The question is about the scenario just studied, not about today's network.
ABOUT_SCENARIO = re.compile(
    r"\b(?:in|with|for|under|of)\s+(?:that|this|the)\s+(?:scenario|what[- ]?if|case|change)\b|\bscenario\b",
    re.IGNORECASE,
)
