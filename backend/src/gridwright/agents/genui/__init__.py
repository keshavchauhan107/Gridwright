"""Generative UI: OpenUI Lang programs shown under assistant messages.

The chat panel renders these programs with OpenUI (https://github.com/thesysdev/openui) using the
component library in ``frontend/src/app/features/genui``. Two sources produce them:

* ``UiBuilder.from_tool`` turns tool results (feeder created, validation, load flow, lists) into cards
  deterministically, so rich answers work with the rule planner and need no LLM.
* LLM agents may write their own fenced ``openui-lang`` block; ``split_fenced`` moves it out of the text.

``system_prompt.txt`` and ``spec.json`` are generated from the frontend schemas with
``npm run genui:prompt``. Positional argument order below must match the Zod key order there.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from gridwright.agents import study_table
from gridwright.agents.study_capacity import current_case, element_name, isolation_note, thermal_margin
from gridwright.analysis.loadflow import loss_quantity, loss_text

HERE = Path(__file__).parent
MAX_BLOCKS = 4
MAX_WEB_SOURCES = 12  # sources listed under one answer (several searches merged)
_FENCE = re.compile(r"```openui-lang[ \t]*\n(.*?)(?:```|\Z)", re.DOTALL)
_DEVICE_LABELS = {
    "breaker": "Breaker",
    "fuse": "Fuse",
    "switch": "Switch",
    "transformer": "Transformer",
    "cable": "Cable",
    "overhead_line": "Overhead line",
}


@cache
def system_prompt() -> str:
    """The OpenUI section for LLM system prompts ('' when the generated file is missing)."""
    path = HERE / "system_prompt.txt"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def split_fenced(text: str) -> tuple[str, list[str]]:
    """Remove ```openui-lang fences from an LLM answer; return the remaining text and the programs."""
    programs = [m.group(1).strip() for m in _FENCE.finditer(text) if m.group(1).strip()]
    return _FENCE.sub("", text).strip(), programs


#: How the values a scenario left open are named on a card.
_OPEN_VALUES = {
    "pf": "power factor {}",
    "connection_line_m": "new line of {} m",
    "inverter_kva": "inverter {} kVA",
    "kwh": "battery {} kWh",
    "on_pu": "switches on at {} pu",
    "off_pu": "switches off at {} pu",
}


def rows_index(rows: list[dict[str, Any]], value: float) -> int:
    """Where a swept value comes in the order it was tried."""
    return next((i for i, x in enumerate(rows) if x["value"] == value), len(rows))


@dataclass(frozen=True)
class Ref:
    name: str


def lit(value: Any) -> str:
    """Serialise a Python value as an OpenUI Lang expression."""
    if isinstance(value, Ref):
        return value.name
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return json.dumps(round(value, 3) if isinstance(value, float) else value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {lit(v)}" for k, v in value.items() if v is not None) + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(lit(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


@dataclass
class _Block:
    key: str
    root: Ref
    statements: list[str]


APPLIABLE = {
    "add_capacitor",
    "add_protection",
    "add_der",
    "set_phase",
    "set_switch",
    "set_source",
    "replace_transformer",
    "set_control",
    "replace_conductor",
}
PHASE2_STUDIES = {
    "protection_adequacy",
    "capacitor_placement",
    "hosting_capacity",
    "bess_siting",
    "losses_energy",
    "contingency_n1",
    "voltage_regulation",
    "unbalance",
    "harmonics",
    "reliability",
    "protection_coordination",
    "arc_flash",
    "motor_starting",
    "yearly_energy",
    "microgrid_island",
}


@dataclass
class UiBuilder:
    """Collects top-level UI blocks for one assistant message."""

    blocks: list[_Block] = field(default_factory=list)
    in_3d: bool = False  # the app has a 3D view: a study's card offers it
    _counter: int = 0
    _pending: list[str] = field(default_factory=list)
    _web_sources: list[dict[str, Any]] = field(default_factory=list)  # this turn's web_search results, merged
    _web_queries: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ low level
    def node(self, component: str, *args: Any) -> Ref:
        """Add a statement ``gpN = Component(args)``; trailing ``None`` arguments are omitted."""
        values = list(args)
        while values and values[-1] is None:
            values.pop()
        self._counter += 1
        ref = Ref(f"gp{self._counter}")
        self._pending.append(f"{ref.name} = {component}({', '.join(lit(v) for v in values)})")
        return ref

    def block(self, key: str, root: Ref, limit: int = MAX_BLOCKS) -> None:
        """Close the statements added since the last block as one top-level block (latest per key wins).

        ``limit`` caps the blocks kept (oldest dropped); a reply built only from static content, like
        ``examples``, may raise it."""
        self.blocks = [b for b in self.blocks if b.key != key]
        self.blocks.append(_Block(key, root, self._pending))
        self._pending = []
        if len(self.blocks) > limit:
            self.blocks = self.blocks[-limit:]

    def program(self) -> str | None:
        if not self.blocks:
            return None
        lines = [f"root = Stack({lit([b.root for b in self.blocks])})"]
        for b in self.blocks:
            lines += b.statements
        return "\n".join(lines)

    # ------------------------------------------------------------------ components
    def actions(self, *buttons: Ref | None) -> Ref | None:
        kept = [b for b in buttons if b is not None]
        return self.node("Actions", kept) if kept else None

    def button(self, label: str, message: str, primary: bool = False) -> Ref:
        return self.node("Button", label, message, "primary" if primary else None)

    def button_3d(self, overlay: str | None, study: str) -> Ref | None:
        """The study's place and colours in the 3D view, where there is one."""
        if not self.in_3d or not overlay:
            return None
        return self.button("See in 3D", f"Show the {overlay} overlay of study {study} in 3D")

    def map_button(self, label: str, feeder: str, view: str | None = None) -> Ref:
        return self.node("MapButton", label, feeder, view)

    def feeder_button(self, result: dict[str, Any]) -> Ref:
        if result.get("has_map", result.get("mode") != "schematic"):
            return self.map_button("Show on map", result["feeder"], "geo")
        return self.map_button("Show schematic", result["feeder"], "schematic")

    def card(self, title: str, children: list[Ref | None], subtitle: str | None = None) -> Ref:
        return self.node("Card", title, [c for c in children if c is not None], subtitle)

    def feeder_form(self, substation: str | None = None, destination: str | None = None) -> None:
        self.block("feeder_form", self.node("FeederForm", substation, destination))

    def examples(self, groups: dict[str, list[str]]) -> None:
        """One card per topic whose buttons send the example question (``/examples``)."""
        for topic, questions in groups.items():
            buttons = [self.button(q, q) for q in questions]
            self.block(f"examples:{topic}", self.card(topic.capitalize(), [self.actions(*buttons)]),
                       limit=max(MAX_BLOCKS, len(groups)))  # fmt: skip

    def usage(self, period: str) -> None:
        """The live panel of ``/usage`` (a chat-shell component: the LLM is not offered it)."""
        self.block("usage", self.node("UsagePanel", period))

    # ------------------------------------------------------------------ tool results
    def from_tool(self, name: str, result: dict[str, Any]) -> None:
        """Add a block for a successful tool result; tools without a view are ignored."""
        if "error" in result or result.get("status") == "awaiting_approval":
            return
        builder = getattr(self, f"_{name}", None)
        if builder is not None:
            builder(result)
            self._pending = []  # drop statements of a builder that bailed out early

    def _create_feeder(self, r: dict[str, Any]) -> None:
        code, s, v, boq = r["feeder"], r["summary"], r["validation"], r["bill_of_quantities"]
        counts = v["counts"]
        metrics: list[dict[str, Any]] = [
            {"label": "DTs", "value": s["transformers"]},
            {"label": "Connected", "value": round(s["connected_load_kva"]), "unit": "kVA"},
            {"label": "Conductor", "value": round(s["conductor_length_m"] / 1000, 2), "unit": "km"},
            {
                "label": "Validation",
                "value": "Passed" if v["passed"] else f"{counts['error']} errors",
                "tone": "ok" if v["passed"] else "bad",
            },
        ]
        if r.get("route"):
            metrics.insert(
                3, {"label": "Route", "value": round(r["route"]["distance_m"] / 1000, 2), "unit": "km"}
            )
        rows: list[list[str | float]] = []
        for item, qty in boq.get("items", {}).items():
            kind, _, equipment = item.partition(":")
            rows.append([_DEVICE_LABELS.get(kind, kind), equipment, qty])
        for equipment, metres in boq.get("conductor_m", {}).items():
            rows.append(
                ["Conductor", equipment, f"{metres / 1000:.2f} km" if metres >= 1000 else f"{metres:.0f} m"]
            )
        notes = [*r.get("warnings", [])]
        if r.get("route", {}) and r["route"].get("warning"):
            notes.append(r["route"]["warning"])
        children = [
            self.node("Metrics", metrics),
            self.node("Table", ["Item", "Equipment", "Qty"], rows) if rows else None,
            *[self.node("Callout", n, "warn") for n in notes[:3]],
            self.actions(
                self.feeder_button(r),
                self.button("Validate", f"Validate feeder {code}", primary=not v["passed"]),
                self.button("Load flow", f"Run load flow on {code}"),
            ),
        ]
        self.block(
            f"feeder:{code}", self.card(f"{code} · {r['name']}", children, f"{r['status']} · {r['mode']}")
        )

    def _import_sld_sketch(self, r: dict[str, Any]) -> None:
        counts, summary = r["counts"], r.get("summary") or {}
        connections = r.get("connections") or {}
        metrics: list[dict[str, Any]] = [
            {"label": "Symbols", "value": r["equipment"]},
            {"label": "Connections", "value": sum(connections.values())},
            {
                "label": "To resolve",
                "value": counts.get("error", 0),
                "tone": "bad" if counts.get("error") else "ok",
            },
            {
                "label": "To check",
                "value": counts.get("warning", 0),
                "tone": "warn" if counts.get("warning") else "ok",
            },
        ]
        findings = [
            {"rule": f["rule"], "severity": f["severity"], "message": f["message"]}
            for f in r["findings"]
            if f["severity"] != "info"
        ]
        children = [
            self.node("Metrics", metrics),
            self.node("Findings", findings, None, r.get("more") or None) if findings else None,
            self.node(
                "Callout",
                "Review the drawing in the panel: confirm proposed connections, fill missing ratings, then approve."
                if not r.get("can_approve")
                else "Ready to approve in the review panel.",
                "info" if not r.get("can_approve") else "ok",
            ),
        ]
        subtitle = f"{summary.get('transformers', 0)} DTs · {summary.get('connected_load_kva', 0):g} kVA"
        self.block(
            f"sketch:{r['sketch']}",
            self.card(f"Hand-drawn SLD · {r.get('feeder_name') or 'new feeder'}", children, subtitle),
        )

    def _validate_feeder(self, r: dict[str, Any]) -> None:
        code, counts = r["feeder"], r["counts"]
        findings = [
            {
                "rule": f["rule"],
                "severity": f["severity"],
                "message": f["message"],
                "fixable": f["fixable"] or None,
            }
            for f in r["findings"]
        ]
        fixable = any(f["fixable"] for f in r["findings"])
        children = [
            self.node(
                "Metrics",
                [
                    {"label": "Errors", "value": counts["error"], "tone": "bad" if counts["error"] else "ok"},
                    {
                        "label": "Warnings",
                        "value": counts["warning"],
                        "tone": "warn" if counts["warning"] else "ok",
                    },
                    {"label": "Notes", "value": counts["info"]},
                ],
            ),
            self.node("Findings", findings, code, r.get("more") or None),
            self.actions(
                self.button("Apply automatic fixes", f"Fix {code}", primary=True) if fixable else None,
                self.feeder_button(r),
                self.button("Load flow", f"Run load flow on {code}"),
            ),
        ]
        status = "passes" if r["passed"] else "fails"
        self.block(f"feeder:{code}", self.card(f"Validation · {code}", children, status))

    def _check_clearances(self, r: dict[str, Any]) -> None:
        code, found = r["feeder"], r["findings"]
        rows = [
            [x["rule"], x["findings"], x["worst"][0]["distance"] if x["worst"] else ""] for x in r["rules"]
        ]
        children = [
            self.node(
                "Metrics",
                [
                    {"label": "Spans checked", "value": r["spans_checked"]},
                    {"label": "Too close", "value": found, "tone": "warn" if found else "ok"},
                    {"label": "Of these doubtful", "value": sum(x["doubtful"] for x in r["rules"])},
                ],
            ),
            self.node("Table", ["Rule", "Places", "Worst"], rows) if rows else None,
            None
            if r["streets_and_buildings_known"] or not r["spans_checked"]
            else self.node("Callout", "Without a map, streets and buildings were not checked.", "warn"),
            self.actions(self.button("Show in 3D", f"Check the clearances of {code}")),
        ]
        self.block(f"clearances:{code}", self.card(f"Clearances · {code}", children, "at the greatest sag"))

    def _run_load_flow(self, r: dict[str, Any]) -> None:
        code = r["feeder"]
        drop = r["max_voltage_drop_pct"]
        loss, unit = loss_quantity(r["losses_kw"])
        children = [
            self.node(
                "Metrics",
                [
                    {"label": "Lowest voltage", "value": round(r["min_voltage_pu"], 3), "unit": "pu"},
                    {
                        "label": "Max drop",
                        "value": round(drop, 2),
                        "unit": "%",
                        "tone": "bad" if drop > 5 else "ok",
                    },
                    {"label": "Max current", "value": r["max_current_a"], "unit": "A"},
                    {"label": "Losses", "value": loss, "unit": unit},
                    {"label": "Load", "value": r["load_kw"], "unit": "kW"},
                ],
            ),
            self.node("BarChart", "Worst voltage drop vs 5 % limit", ["Max drop"], [round(drop, 2)], "%", 5),
            None if r["converged"] else self.node("Callout", "The load flow did not converge.", "bad"),
            self.actions(self.button("Validate", f"Validate feeder {code}"), self.feeder_button(r)),
        ]
        sub = f"converged in {r['iterations']} iterations" if r["converged"] else "not converged"
        self.block(f"loadflow:{code}", self.card(f"Load flow · {code}", children, sub))

    def _study_result(self, r: dict[str, Any]) -> None:
        self._study_result_cards(r)
        if r.get("network_state") == "changed":
            self._earlier_result(r["study_id"])
        if r.get("by_feeder"):
            self._by_feeder(r)

    def _earlier_result(self, sid: str) -> None:
        children: list[Ref | None] = [
            self.node("Callout", "The network was changed after this study ran.", "warn"),
            self.actions(self.button("Run again", f"Run study {sid} again", True)),
        ]
        self.block(f"study:{sid}:earlier", self.card("Earlier result", children))

    def _by_feeder(self, r: dict[str, Any]) -> None:
        """Several feeders of a substation: one row per feeder, and N-1 backfeeds between them."""
        rows, back = [], []
        for code, f in r["by_feeder"].items():
            if code.startswith("_"):
                continue
            rows.append([code, f.get("min_voltage_pu", ""), f.get("max_line_loading_pct", ""),
                         f.get("max_transformer_loading_pct", ""), loss_text(f.get("losses_kw")), f.get("load_kw", ""),
                         f.get("violations", "")])  # fmt: skip
            for b in f.get("backfed_by") or []:
                back.append([b.get("outage"), code, b.get("from_feeder"), b.get("tie"), b.get("restored_kw"),
                             b.get("unserved_kw")])  # fmt: skip
        children: list[Ref | None] = [self.node("Table", ["Feeder", "Lowest V (pu)", "Max line %", "Max DT %",
                                                          "Losses", "Load kW", "Violations"], rows)]  # fmt: skip
        if back:
            children.append(self.node("Table", ["Outage", "Feeder", "Backfed from", "Tie", "Restored kW", "Unserved kW"],
                                      back[:12]))  # fmt: skip
        ties = (r.get("merge") or {}).get("ties") or {}
        children.append(
            self.node(
                "Callout",
                f"{len(rows)} feeders studied together at the substation bus; "
                f"{len(ties)} tie switch(es) between them in the data.",
                "info",
            )
        )
        self.block(
            f"study:{r['study_id']}:feeders",
            self.card(f"Per feeder · {r['feeder']}", children, "OpenDSS · several feeders"),
        )

    def _study_result_cards(self, r: dict[str, Any]) -> None:
        """Card for a Gridwright Study result (OpenDSS power flow, load growth or what-if)."""
        phase2 = [k for k in r.get("study_types") or [] if k in PHASE2_STUDIES]
        if phase2 and "delta" not in r:
            self._study_phase2(r, phase2[0])
            return
        code, sid = r["feeder"], r["study_id"]
        s = r.get("summary") or {}
        lim = r.get("limits") or {}
        vmin_lim, vmax_lim = lim.get("vmin_pu", 0.95), lim.get("vmax_pu", 1.05)
        load_lim = lim.get("line_loading_max_pct", 100)

        def tone(ok: bool) -> str:
            return "ok" if ok else "bad"

        metrics = []
        if "min_voltage_pu" in s:
            metrics.append({"label": "Lowest voltage", "value": round(s["min_voltage_pu"], 3), "unit": "pu",
                            "tone": tone(s["min_voltage_pu"] >= vmin_lim)})  # fmt: skip
        if "max_voltage_pu" in s:
            metrics.append({"label": "Highest voltage", "value": round(s["max_voltage_pu"], 3), "unit": "pu",
                            "tone": tone(s["max_voltage_pu"] <= vmax_lim)})  # fmt: skip
        if "max_line_loading_pct" in s:
            metrics.append({"label": "Max line loading", "value": round(s["max_line_loading_pct"]), "unit": "%",
                            "tone": tone(s["max_line_loading_pct"] <= load_lim)})  # fmt: skip
        if "substation_transformer_loading_pct" in s:
            loading = s["substation_transformer_loading_pct"]
            metrics.append({"label": "Substation transformer", "value": round(loading), "unit": "%",
                            "tone": tone(loading <= lim.get("transformer_loading_max_pct", 100))})  # fmt: skip
        if s.get("losses_kw") is not None:
            loss, unit = loss_quantity(s["losses_kw"])
            metrics.append({"label": "Losses", "value": loss, "unit": unit})
        metrics.append(
            {"label": "Violations", "value": s.get("violations", 0), "tone": tone(not s.get("violations"))}
        )
        children: list[Ref | None] = [self.node("Metrics", metrics)]
        case = current_case(r)
        if thermal := case.get("thermal"):
            closest = thermal[0]
            children.append(
                self.node("Callout", "Closest thermal limit · " + thermal_margin(closest), "info")
            )
            ref = closest["id"]
            children.append(
                self.actions(
                    self.node("MapButton", f"Show {element_name(ref)} in schematic", code, "schematic", ref)
                )
            )
        if capacity := r.get("capacity"):
            margins = []
            for name, values in capacity.items():
                for item in values.get("thermal", []):
                    margins.append([name.title(), item["id"], f"{item['margin_pp']:.2f} pp"])
                for item in values.get("voltage", []):
                    margins.append(
                        [name.title(), f"{item['id']} ({item['bound']})", f"{item['margin_pu']:.5f} pu"]
                    )
            if margins:
                children.append(self.node("Table", ["Case", "Limit at element", "Margin"], margins))
        if note := isolation_note(case):
            children.append(self.node("Callout", note, "info"))
        scenario = "delta" in r
        if scenario:
            rows: list[list[Any]] = []
            for label, key, unit, digits in (
                ("Lowest voltage", "min_voltage_pu", "pu", 3),
                ("Highest voltage", "max_voltage_pu", "pu", 3),
                ("Max line loading", "max_line_loading_pct", "%", 0),
                ("Max transformer loading", "max_transformer_loading_pct", "%", 0),
                ("Substation transformer loading", "substation_transformer_loading_pct", "%", 0),
                ("Losses", "losses_kw", "", 0),
                ("Reverse flow", "reverse_flow_kw", "kW", 0),
                ("Violations", "violations", "", 0),
            ):
                b, a = (r.get("base") or {}).get(key), (r.get("scenario") or {}).get(key)
                if b is None and a is None:
                    continue
                if key == "losses_kw":
                    delta = loss_text(a - b) if a is not None and b is not None else "unavailable"
                    rows.append([label, loss_text(b), loss_text(a), delta])
                    continue
                b, a = b or 0, a or 0
                d = a - b
                rows.append([f"{label} ({unit})" if unit else label, round(b, digits), round(a, digits),
                             ("+" if d > 0 else "") + str(round(d, digits))])  # fmt: skip
            children.append(self.node("Table", ["", "Today", "Scenario", "Change"], rows))
            light = (r.get("by_level") or {}).get("0.1")
            if light:
                sc = light.get("scenario") or {}
                children.append(self.node(
                    "Callout",
                    f"At light load (10 %): highest voltage {sc.get('max_voltage_pu', 0):.3f} pu, reverse flow "
                    f"{sc.get('reverse_flow_kw', 0):.0f} kW.",
                    "warn" if sc.get("max_voltage_pu", 0) > vmax_lim or sc.get("reverse_flow_kw", 0) > 0 else "info",
                ))  # fmt: skip
            for res in (r.get("resolved") or [])[:3]:
                if res.get("connection"):
                    children.append(self._connection_note(res, lim))
                elif res.get("place") and res.get("distance_m") is not None:
                    children.append(self.node(
                        "Callout", f"{res['place']} connected at the nearest network node, {res['distance_m']:.0f} m "
                        f"away ({res['summary']}).", "info"))  # fmt: skip
                if states := res.get("state_by_level"):
                    text = ", ".join(f"{float(lv) * 100:g} % load: {state}" for lv, state in states.items())
                    children.append(self.node("Callout", f"{res['summary']}: {text}.", "info"))
                elif res.get("note"):
                    children.append(self.node("Callout", f"{res['summary']}: {res['note']}.", "info"))
            for warning in (r.get("diagnostics") or {}).get("warnings") or []:
                children.append(self.node("Callout", f"{warning}.", "warn"))
            children += self._sweep(r, vmin_lim)
            children += self._compared_with(r)
        new = r.get("violations_new") if scenario else r.get("violations")
        if new:
            rows = [[f["rule_id"], f["title"], f["message"][:90]] for f in new[:8]]
            children.append(self.node("Table", ["Rule", "Problem", "Where"], rows))
        elif scenario:
            children.append(self.node("Callout", "No new limit violations.", "ok"))
        growth = (r.get("details") or {}).get("load_growth")
        if growth:
            curve = growth["curve"]
            children.append(self.node(
                "BarChart", "Lowest voltage as load grows", [f"x{c['factor']:g}" for c in curve],
                [round(c.get("min_voltage_pu") or 0, 3) for c in curve], "pu", vmin_lim))  # fmt: skip
            first = growth.get("first_binding_factor") or {}
            if first:
                text = ", ".join(
                    f"{rule} at x{f:g}" for rule, f in sorted(first.items(), key=lambda kv: kv[1])
                )
                children.append(self.node("Callout", f"Limits first reached: {text}.", "warn"))
        recs = [] if phase2 else r.get("recommendations") or []  # with a study, its card shows them
        if recs:
            children.append(self._recs_table(recs))
        n_assume = len(r.get("assumptions") or [])
        if n_assume:
            # what the scenario itself left open comes first: those values are easy to give
            own = [a for a in r["assumptions"] if str(a.get("element", "")).startswith("scenario:")]
            if own:
                text = ", ".join(
                    _OPEN_VALUES.get(a["field"], a["field"].replace("_", " ") + " {}").format(a["value"])
                    for a in own[:6]
                )
                children.append(self.node("Callout", f"Assumed for this scenario: {text}.", "info"))
            if n_assume > len(own):
                fields = sorted({a["field"] for a in r["assumptions"] if a not in own})
                children.append(self.node("Callout", f"Defaults used for missing data ({n_assume - len(own)}): "
                                                     f"{', '.join(fields[:5])}.", "info"))  # fmt: skip
        overlays = r.get("overlays") or {}
        shown = [name for name in ("delta_voltage", "voltage", "loading") if name in overlays]
        buttons = [self.button(f"Map: {name.replace('_', ' ')}", f"Show the {name} overlay of study {sid}")
                   for name in shown]  # fmt: skip
        for x in recs[:2]:
            edits = x.get("scenario", {}).get("edits") or []
            if edits:
                buttons.append(self.button(f"Try: {x['title'][:40]}",
                                           f"What if, on feeder {code}: {x['title']} (scenario edits {edits})"))  # fmt: skip
        first = r.get("primary_overlay") or next(iter(shown), None)
        children.append(self.actions(*buttons[:5], self.button_3d(first, sid)))
        kind = "What-if" if scenario else {"load_growth": "Load growth"}.get(
            (r.get("study_types") or [""])[0], "Power flow")  # fmt: skip
        title = f"{kind} · {r.get('scenario_name') or code}" if scenario else f"{kind} · {code}"
        engine = r.get("engine") or {}
        sub = f"OpenDSS · {code} · " + ("converged" if engine.get("converged") else "NOT converged")
        if revision := r.get("input_revision"):
            sub += f" · input {revision[:12]}"
        self.block(f"study:{sid}", self.card(title, children, sub))
        # a what-if that also ran engineering studies: one card per study, under the scenario (table and
        # recommendations belong to the last one, as in the result)
        for k in phase2:
            self._study_phase2(r, k, key=f"study:{sid}:{k}", full=k == phase2[-1])

    def _connection_note(self, res: dict[str, Any], limits: dict[str, Any]) -> Ref:
        """The new line to a place away from the network, and the voltage at its end."""
        line = res["connection"]
        at_peak: dict[str, Any] = next(iter((line.get("by_level") or {}).values()), {})
        volts = [x["voltage_pu"] for x in (line.get("by_level") or {}).values()]
        ok = all(limits.get("vmin_pu", 0.95) <= v <= limits.get("vmax_pu", 1.05) for v in volts)
        text = f"{res.get('place') or 'The connection point'} is {line['length_m'] / 1000:.2f} km from the network"
        text += f": a straight new line from {line['from_node']} was added (default conductor)"
        if at_peak:
            text += (
                f". At its end {at_peak['voltage_pu']:.3f} pu, line loaded to {at_peak['loading_pct']:.0f} %"
            )
        return self.node("Callout", text + ".", "info" if ok else "warn")

    def _sweep(self, r: dict[str, Any], vmin: float) -> list[Ref | None]:
        """One number of the scenario stepped through several values."""
        sweep = (r.get("details") or {}).get("sweep")
        if not sweep:
            return []
        unit = f" {sweep['unit']}" if sweep.get("unit") else ""
        rows = sweep["rows"]
        out: list[Ref | None] = [
            self.node(
                "LineChart",
                f"{sweep['field']} stepped through {len(rows)} values",
                [f"{x['value']:g}{unit}" for x in rows],
                [
                    {"name": "lowest voltage (pu)", "values": [x.get("min_voltage_pu") for x in rows]},
                    {"name": "highest voltage (pu)", "values": [x.get("max_voltage_pu") for x in rows]},
                    {
                        "name": "line loading (%)",
                        "values": [x.get("max_line_loading_pct") for x in rows],
                        "axis": "right",
                    },
                ],
                "pu",
                "%",
            )
        ]
        broken = sorted((sweep.get("first_break") or {}).items(), key=lambda kv: rows_index(rows, kv[1]))
        if broken:
            titles = sweep.get("titles") or {}
            text = ", ".join(f"{titles.get(rule, rule)} at {value:g}{unit}" for rule, value in broken)
            best = sweep.get("largest_without_new_violation")
            text += (
                f". Largest value tried without a new violation: {best:g}{unit}" if best is not None else ""
            )
            out.append(self.node("Callout", f"Limits first broken: {text}.", "warn"))
        else:
            out.append(self.node("Callout", "No value tried breaks a new limit.", "ok"))
        return out

    def _compared_with(self, r: dict[str, Any]) -> list[Ref | None]:
        """The scenario beside an earlier study (``compare_with``)."""
        other = r.get("compared_with")
        if not other or not other.get("by_level"):
            return []
        level, figures = next(iter(other["by_level"].items()))
        mine = ((r.get("by_level") or {}).get(level) or {}).get("scenario") or {}
        name = other.get("scenario_name") or other["study_id"]
        rows: list[list[Any]] = []
        for label, key, digits in (
            ("Lowest voltage (pu)", "min_voltage_pu", 3),
            ("Highest voltage (pu)", "max_voltage_pu", 3),
            ("Max line loading (%)", "max_line_loading_pct", 1),
            ("Max transformer loading (%)", "max_transformer_loading_pct", 1),
            ("Losses (kW)", "losses_kw", 1),
        ):
            a, b = figures["other"].get(key), mine.get(key)
            if a is not None and b is not None:
                d = round(b - a, digits) or 0.0  # not "-0"
                rows.append([label, round(a, digits), round(b, digits), f"{'+' if d > 0 else ''}{d:g}"])
        out: list[Ref | None] = [self.node("Table", ["", name[:28], "This scenario", "Change"], rows)]
        if not other.get("same_network"):
            out.append(self.node("Callout", f"The network has changed since {name} was studied.", "warn"))
        return out

    def _study_rows(self, r: dict[str, Any]) -> None:
        """Rows of a study's results table (tool ``study_table``)."""
        self._study_rows_card(r)
        if r.get("network_state") == "changed":
            self._earlier_result(r["study_id"])

    def _study_rows_card(self, r: dict[str, Any]) -> None:
        if not r.get("rows"):
            text = study_table.answer(r).replace("**", "")  # a callout shows plain text
            asked = r.get("asked") or {}
            fine = r["total"] and not r.get("not_found") and {"at_least", "at_most"} & asked.keys()
            note = self.node("Callout", text, "ok" if fine else "info")
            self.block("study-rows", self.card(study_table.heading(r), [note], r["feeder"]))
            return
        columns = study_table.card_columns(r)
        rows = []
        for row in r["rows"][:15]:
            cells = [study_table.element(row) if c == "id" else row.get(c) for c in columns]
            rows.append(["" if v is None else v for v in cells])
        children: list[Ref | None] = [
            self.node("Table", [study_table.LABELS.get(c, c) for c in columns], rows)
        ]
        notes = []
        if r["matched"] > len(rows):
            notes.append(f"{len(rows)} of {r['matched']} shown")
        elif r["matched"] < r["total"]:
            notes.append(f"{r['matched']} of {r['total']} {r['kind']}")
        if r["matched"] > 1 and (total := (r.get("totals") or {}).get(r["sort"])) is not None:
            notes.append(f"together {total:,.1f} {r['unit']}".strip())
        if stats := r.get("stats"):
            notes.append(f"average {stats['mean']:,.4g} {r['unit']}".strip())
        if r.get("not_found"):
            notes.append("not found: " + ", ".join(r["not_found"]))
        if notes:
            children.append(self.node("Callout", "; ".join(notes) + ".", "info"))
        first = str(r["rows"][0]["id"])
        prefix = {"sections": "section:", "nodes": "node:", "laterals": "section:"}.get(r["kind"], "")
        on_network = not first.startswith(("scenario:", "main"))
        overlay = (
            "loading"
            if r["sort"] in ("loading_pct", "current_a", "max_loading_pct", "spare_a")
            else "voltage"
        )
        children.append(
            self.actions(
                self.node("MapButton", f"Show {element_name(first)} in schematic", r.get("on_map") or r["feeder"], "schematic",
                          f"{prefix}{first}") if on_network else None,
                self.button(f"Map: {overlay}", f"Show the {overlay} overlay of study {r['study_id']}")
                if overlay in (r.get("overlays") or []) else None,
            )
        )  # fmt: skip
        today = "the network as it was" if r.get("network_state") == "changed" else "today's network"
        case = {"base": today, "change": f"change from {today}"}.get(r["case"], "")
        if r.get("scenario_name") and r["case"] != "base":
            case = f"{r['scenario_name']}{', ' + case if case else ''}"
        level = "peak load" if r["level"] == 1 else f"{r['level'] * 100:g} % load"
        sub = f"OpenDSS · {r['feeder']} · {case or today} · {level}"
        key = f"study-rows:{r['study_id']}:{r['kind']}:{r['sort']}:{r['case']}"
        self.block(key, self.card(study_table.heading(r), children, sub))

    def _recs_table(self, recs: list[dict[str, Any]]) -> Ref:
        """Recommendations with their verified effect and, when priced, yearly benefit and payback."""
        priced = any(x.get("economics") for x in recs)
        rows = []
        for x in recs:
            row = [x["title"], ", ".join(f"{k} {v}" for k, v in (x.get("effect") or {}).items())]
            if priced:
                e = x.get("economics") or {}
                cur = e.get("currency", "")
                row += [f"{cur} {e['annual_benefit']:,}/yr" if e else "",
                        (f"{e['simple_payback_years']:g} yr" if e.get("simple_payback_years") else
                         "immediate" if e and not e.get("capex") else "")]  # fmt: skip
            rows.append(row)
        cols = ["Recommendation", "Effect (verified)"] + (["Benefit", "Payback"] if priced else [])
        return self.node("Table", cols, rows)

    def _study_phase2(self, r: dict[str, Any], kind: str, key: str | None = None, full: bool = True) -> None:
        """Card for protection adequacy, capacitor placement or hosting capacity: key figures, the study's table,
        recommendations, and how much of it rests on assumed data."""
        code, sid, s = r["feeder"], r["study_id"], r.get("summary") or {}
        metrics: list[dict[str, Any]] = []
        notes: list[Ref | None] = []
        if kind == "protection_adequacy":
            title = f"Protection adequacy · {code}"
            metrics = [
                {"label": "Devices", "value": s.get("devices", 0)},
                {"label": "Fail fault duty", "value": s.get("devices_failing_duty", 0),
                 "tone": "bad" if s.get("devices_failing_duty") else "ok"},
                {"label": "Miss zone-end faults", "value": s.get("devices_failing_reach", 0),
                 "tone": "bad" if s.get("devices_failing_reach") else "ok"},
                {"label": "Max fault", "value": s.get("max_fault_ka"), "unit": "kA"},
            ]  # fmt: skip
            assumed, odd = s.get("ratings_assumed", 0), s.get("ratings_implausible", 0)
            if assumed:
                notes.append(self.node(
                    "Callout", f"{assumed} of {s.get('devices', 0)} interrupting ratings are defaults"
                    + (f" ({odd} because the value in the data is implausible)" if odd else "")
                    + ". Relay pickups are estimated from load. Check the real ratings before acting.", "warn"))  # fmt: skip
            if s.get("sections_not_cleared"):
                notes.append(self.node("Callout", f"{s['sections_not_cleared']} sections have faults the covering "
                                                  "device may not see.", "bad"))  # fmt: skip
        elif kind == "capacitor_placement":
            title = f"Capacitor placement · {code}"
            before, after = s.get("losses_before_kw", 0), s.get("losses_after_kw", 0)
            metrics = [
                {"label": "Banks", "value": s.get("banks", 0)},
                {"label": "Total", "value": s.get("total_kvar", 0), "unit": "kvar"},
                {"label": "Losses", "value": f"{before:.1f} → {after:.1f}", "unit": "kW",
                 "tone": "ok" if after <= before else "bad"},
                {"label": "Lowest voltage", "value": f"{s.get('min_voltage_before_pu', 0):.3f} → "
                                                     f"{s.get('min_voltage_after_pu', 0):.3f}", "unit": "pu"},
            ]  # fmt: skip
            if not s.get("banks") and s.get("no_bank_reason"):
                notes.append(self.node("Callout", f"No bank proposed: {s['no_bank_reason']}.", "info"))
        elif kind == "bess_siting":
            title = f"Battery siting · {code}"
            metrics = [
                {"label": "Containers", "value": s.get("containers", 0)},
                {"label": "Sites", "value": s.get("sites", 0)},
                {
                    "label": "Peak",
                    "value": f"{s.get('peak_before_kw', 0):.0f} → {s.get('peak_after_kw', 0):.0f}",
                    "unit": "kW",
                },
                {"label": "Peak cut", "value": s.get("peak_reduction_pct", 0), "unit": "%", "tone": "ok"},
            ]
            hourly = ((r.get("details") or {}).get("bess_siting") or {}).get("hourly") or []
            if hourly:
                notes.append(
                    self.node(
                        "LineChart",
                        "Feeder head power over the day, and battery charge",
                        [f"{h['hour']:02d}" for h in hourly],
                        [
                            {"name": "without batteries", "values": [h["head_before_kw"] for h in hourly]},
                            {"name": "with batteries", "values": [h["head_after_kw"] for h in hourly]},
                            {"name": "charge (%)", "values": [h["soc_pct"] for h in hourly], "axis": "right"},
                        ],
                        "kW",
                        "%",
                    )
                )
            per = ((r.get("details") or {}).get("bess_siting") or {}).get("per_count") or []
            if per:
                notes.append(
                    self.node(
                        "BarChart",
                        "Peak reduction by number of containers",
                        [f"{p['containers']}" for p in per],
                        [p["reduction_pct"] for p in per],
                        "%",
                    )
                )
            if s.get("target_peak_reduction_pct") is not None and not s.get("target_met"):
                notes.append(
                    self.node(
                        "Callout",
                        f"The {s['target_peak_reduction_pct']:g}% target is not reached with "
                        f"the allowed containers.",
                        "warn",
                    )
                )
            if s.get("hours_with_new_violations"):
                notes.append(
                    self.node(
                        "Callout",
                        f"{s['hours_with_new_violations']} hours get new limit violations "
                        "with this schedule (see findings).",
                        "warn",
                    )
                )
        elif kind == "losses_energy":
            title = f"Energy losses · {code}"
            metrics = [
                {"label": "Delivered", "value": round(s.get("energy_load_kwh", 0)), "unit": "kWh/day"},
                {"label": "Lost", "value": round(s.get("energy_losses_kwh", 0)), "unit": "kWh/day"},
                {"label": "Loss share", "value": s.get("losses_pct_energy", 0), "unit": "%"},
                {
                    "label": "Per year",
                    "value": s.get("annual_losses_mwh_estimate"),
                    "unit": "MWh (day x 365)",
                },
            ]
            hourly = ((r.get("details") or {}).get("losses_energy") or {}).get("hourly") or []
            if hourly:
                notes.append(
                    self.node(
                        "LineChart",
                        "Load and losses over the day",
                        [f"{h['hour']:02d}" for h in hourly],
                        [
                            {"name": "load (kW)", "values": [h["load_kw"] for h in hourly]},
                            {
                                "name": "losses (kW)",
                                "values": [h["losses_kw"] for h in hourly],
                                "axis": "right",
                            },
                        ],
                        "kW",
                        "kW",
                    )
                )
        elif kind == "voltage_regulation":
            title = f"Voltage regulation · {code}"
            metrics = [
                {"label": "Regulator units", "value": s.get("regulators", 0)},
                {"label": "Tap changes/day", "value": s.get("tap_ops_per_day", 0)},
                {
                    "label": "CVR set point",
                    "value": f"{s.get('cvr_setpoint_today_pu', 1):.3f} → {s.get('cvr_setpoint_pu', 1):.3f}",
                    "unit": "pu",
                },
                {
                    "label": "Energy saved",
                    "value": s.get("cvr_energy_saving_pct", 0),
                    "unit": "%",
                    "tone": "ok" if s.get("cvr_energy_saving_pct") else None,
                },
            ]
            hourly = ((r.get("details") or {}).get("voltage_regulation") or {}).get("hourly") or []
            if hourly and s.get("cvr_setpoint_pu", 1) < s.get("cvr_setpoint_today_pu", 1):
                notes.append(
                    self.node(
                        "LineChart",
                        "Lowest voltage over the day",
                        [f"{h['hour']:02d}" for h in hourly],
                        [
                            {"name": "today", "values": [h["min_voltage_today_pu"] for h in hourly]},
                            {"name": "with CVR", "values": [h["min_voltage_cvr_pu"] for h in hourly]},
                        ],
                        "pu",
                    )
                )
            if s.get("cvr_note"):
                notes.append(self.node("Callout", f"CVR: {s['cvr_note']}.", "info"))
        elif kind == "unbalance":
            title = f"Phase unbalance · {code}"
            metrics = [
                {
                    "label": "Worst VUF",
                    "value": s.get("max_vuf_pct"),
                    "unit": "%",
                    "tone": "bad" if s.get("nodes_over_limit") else "ok",
                },
                {
                    "label": "Head current unbalance",
                    "value": s.get("head_current_unbalance_pct"),
                    "unit": "%",
                },
                {
                    "label": "After moves",
                    "value": s.get("head_current_unbalance_after_pct", s.get("head_current_unbalance_pct")),
                    "unit": "%",
                    "tone": "ok",
                },
                {"label": "Laterals to move", "value": s.get("moves", 0)},
            ]
            pk = s.get("phase_kw") or {}
            if pk:
                notes.append(
                    self.node("BarChart", "Load per phase", list(pk), [round(v) for v in pk.values()], "kW")
                )
        elif kind == "harmonics":
            title = f"Harmonics · {code}"
            metrics = [
                {
                    "label": "Highest THD",
                    "value": s.get("max_thd_pct"),
                    "unit": "%",
                    "tone": "bad" if s.get("nodes_over_thd") else "ok",
                },
                {
                    "label": "Nodes over THD limit",
                    "value": s.get("nodes_over_thd", 0),
                    "tone": "bad" if s.get("nodes_over_thd") else "ok",
                },
                {"label": "Over single-harmonic limit", "value": s.get("nodes_over_individual", 0)},
                {
                    "label": "Capacitors near resonance",
                    "value": s.get("resonance_risks", 0),
                    "tone": "warn" if s.get("resonance_risks") else "ok",
                },
            ]
            if s.get("assessed") is False:
                notes.append(self.node("Callout", f"Not assessed: {s.get('reason')}.", "bad"))
            notes.append(
                self.node(
                    "Callout",
                    "IEEE 519 voltage limits: THD 5 % / single 3 % at medium voltage, "
                    "8 % / 5 % at low voltage. Load spectra are typical values.",
                    "info",
                )
            )
        elif kind == "yearly_energy":
            title = f"A year of energy · {code}"
            metrics = [
                {"label": "Delivered", "value": s.get("energy_load_mwh"), "unit": "MWh"},
                {"label": "Lost", "value": s.get("energy_losses_mwh"), "unit": "MWh"},
                {"label": "Peak", "value": s.get("peak_kw"), "unit": "kW"},
                {
                    "label": "Hours under voltage",
                    "value": s.get("hours_undervoltage", 0),
                    "tone": "bad" if s.get("hours_undervoltage") else "ok",
                },
                {
                    "label": "Hours overloaded",
                    "value": s.get("hours_overload", 0),
                    "tone": "bad" if s.get("hours_overload") else "ok",
                },
            ]
            monthly = ((r.get("details") or {}).get("yearly_energy") or {}).get("monthly") or []
            if monthly:
                notes.append(self.node(
                    "LineChart", "Energy by month", [str(m.get("month"))[:3] for m in monthly],
                    [{"name": "load (MWh)", "values": [m.get("load_mwh") for m in monthly]},
                     {"name": "losses (MWh)", "values": [m.get("losses_mwh") for m in monthly], "axis": "right"}],
                    "MWh", "MWh"))  # fmt: skip
            notes.append(
                self.node(
                    "Callout",
                    f"Method: {s.get('method')}. Monthly and weekend shapes are a typical "
                    "climate profile unless 8760 values are given.",
                    "info",
                )
            )
        elif kind == "microgrid_island":
            title = f"Microgrid island · {code}"
            metrics = [
                {
                    "label": "Holds",
                    "value": "yes" if s.get("holds") else "no",
                    "tone": "ok" if s.get("holds") else "bad",
                },
                {"label": "Island peak", "value": s.get("island_peak_load_kw"), "unit": "kW"},
                {"label": "Battery needed", "value": s.get("battery_kwh_needed"), "unit": "kWh"},
                {
                    "label": "Unserved",
                    "value": s.get("unserved_kwh", 0),
                    "unit": "kWh",
                    "tone": "bad" if s.get("unserved_kwh") else "ok",
                },
            ]
            rows = (((r.get("details") or {}).get("microgrid_island") or {}).get("outage") or {}).get(
                "rows"
            ) or []
            if rows:
                notes.append(self.node(
                    "LineChart", "During the outage", [str(x.get("hour")) for x in rows],
                    [{"name": "load kW", "values": [x.get("load_kw") for x in rows]},
                     {"name": "PV kW", "values": [x.get("pv_kw") for x in rows]},
                     {"name": "battery kW", "values": [x.get("battery_kw") for x in rows]},
                     {"name": "stored kWh", "values": [x.get("stored_kwh") for x in rows], "axis": "right"}],
                    "kW", "kWh"))  # fmt: skip
            if not s.get("holds") and s.get("reason"):
                notes.append(self.node("Callout", f"Why not: {s['reason']}.", "bad"))
        elif kind == "protection_coordination":
            title = f"Protection coordination · {code}"
            metrics = [
                {"label": "Pairs checked", "value": s.get("pairs", 0)},
                {
                    "label": "Miscoordinated",
                    "value": s.get("miscoordinated", 0),
                    "tone": "bad" if s.get("miscoordinated") else "ok",
                },
                {"label": "Worst margin", "value": s.get("worst_margin_s"), "unit": "s"},
                {"label": "After re-grading", "value": s.get("miscoordinated_after_grading"), "tone": "ok"},
            ]
            notes.append(
                self.node(
                    "Callout",
                    f"Curves: {s.get('curves_assumed', 0)} chosen from ratings (IEC standard "
                    "inverse relays, K-link fuses, recloser A/D) - give real settings for a "
                    "settings study. Suggested time dials are in the result.",
                    "info",
                )
            )
        elif kind == "arc_flash":
            title = f"Arc flash · {code}"
            metrics = [
                {
                    "label": "Worst incident energy",
                    "value": s.get("max_incident_energy_cal_cm2"),
                    "unit": "cal/cm²",
                    "tone": "bad" if (s.get("max_incident_energy_cal_cm2") or 0) > 8 else "ok",
                },
                {
                    "label": "Above 40 cal/cm²",
                    "value": s.get("locations_over_40", 0),
                    "tone": "bad" if s.get("locations_over_40") else "ok",
                },
                {"label": "PPE 3 or more", "value": s.get("locations_over_8", 0)},
                {"label": "2-second rule", "value": s.get("two_second_rule", 0)},
            ]
            ppe = s.get("ppe_counts") or {}
            if ppe:
                notes.append(self.node("BarChart", "Locations by PPE category", [str(k) for k in ppe],
                                       list(ppe.values()), "locations"))  # fmt: skip
            notes.append(
                self.node(
                    "Callout",
                    "IEEE 1584-2018 (VCB, typical gaps and working distances); clearing "
                    "times from assumed protection curves.",
                    "info",
                )
            )
        elif kind == "motor_starting":
            title = f"Motor starting · {code}"
            metrics = [
                {
                    "label": "Dip at motor",
                    "value": s.get("dip_motor_pct"),
                    "unit": "%",
                    "tone": "bad"
                    if (s.get("dip_motor_pct") or 0) > (s.get("dip_motor_limit_pct") or 15)
                    else "ok",
                },
                {
                    "label": "Worst customer dip",
                    "value": s.get("max_dip_others_pct"),
                    "unit": "%",
                    "tone": "bad"
                    if (s.get("max_dip_others_pct") or 0) > (s.get("dip_others_limit_pct") or 4)
                    else "ok",
                },
                {"label": "Starter needed", "value": s.get("recommended_starter") or s.get("starter")},
                {"label": "Up to speed", "value": s.get("acceleration_time_s"), "unit": "s"},
            ]
            dyn = ((r.get("details") or {}).get("motor_starting") or {}).get("dynamics") or []
            if dyn and dyn[0].get("series"):
                ser = dyn[0]["series"][::5]
                notes.append(self.node(
                    "LineChart", f"Start with {dyn[0].get('starter', s.get('starter'))}", [f"{p['t_s']:.1f}" for p in ser],
                    [{"name": "bus voltage (pu)", "values": [p.get("v_bus_pu") for p in ser]},
                     {"name": "speed (pu)", "values": [p.get("speed_pu") for p in ser]}], "pu"))  # fmt: skip
            if not s.get("can_start", True):
                notes.append(self.node("Callout", "The motor may not accelerate at this voltage.", "bad"))
        elif kind == "reliability":
            title = f"Reliability · {code}"
            metrics = [
                {"label": "SAIFI", "value": s.get("saifi"), "unit": "/yr"},
                {"label": "SAIDI", "value": s.get("saidi_h"), "unit": "h/yr"},
                {"label": "CAIDI", "value": s.get("caidi_h"), "unit": "h"},
                {"label": "MAIFI", "value": s.get("maifi"), "unit": "/yr"},
                {"label": "Energy not supplied", "value": s.get("ens_kwh"), "unit": "kWh/yr"},
            ]
            if s.get("saidi_after_h") is not None:
                notes.append(
                    self.node(
                        "BarChart",
                        "SAIDI with the proposed protection",
                        ["today", "proposed"],
                        [s.get("saidi_h"), s.get("saidi_after_h")],
                        "h/yr",
                    )
                )
            notes.append(
                self.node(
                    "Callout",
                    f"Per {s.get('basis') or 'supply point'} ({s.get('customers')}); "
                    f"fuse-saving {'on' if s.get('fuse_saving') else 'off'}, "
                    f"{s.get('reclosing_devices', 0)} reclosing device(s). Failure rates, "
                    "temporary-fault share and repair times are typical values unless "
                    "given.",
                    "info",
                )
            )
        elif kind == "contingency_n1":
            title = f"N-1 contingencies · {code}"
            metrics = [
                {"label": "Outages tested", "value": s.get("contingencies", 0)},
                {"label": "Tie switches", "value": s.get("ties", 0)},
                {"label": "Restorable", "value": s.get("restorable", 0), "tone": "ok"},
                {
                    "label": "Leave load unserved",
                    "value": s.get("with_unserved_load", 0),
                    "tone": "bad" if s.get("with_unserved_load") else "ok",
                },
            ]
            if not s.get("ties"):
                notes.append(
                    self.node(
                        "Callout",
                        "The feeder has no normally-open tie in the data, so no outage can be backfed.",
                        "info",
                    )
                )
        else:
            title = f"PV hosting capacity · {code}"
            metrics = [
                {"label": "Nodes tested", "value": s.get("nodes_tested", 0)},
                {"label": "Lowest", "value": s.get("min_hosting_kw"), "unit": "kW", "tone": "warn"},
                {"label": "Median", "value": s.get("median_hosting_kw"), "unit": "kW"},
                {"label": "Highest", "value": s.get("max_hosting_kw"), "unit": "kW", "tone": "ok"},
            ]  # fmt: skip
            binds = s.get("binding_limits") or {}
            if s.get("not_assessed_reason"):
                notes.append(self.node("Callout", f"Not assessed: {s['not_assessed_reason']}.", "bad"))
            if binds:
                text = ", ".join(f"{k.replace('_', ' ')} at {v} nodes" for k, v in binds.items())
                notes.append(self.node("Callout", f"Limits reached first: {text}.", "info"))
        children: list[Ref | None] = [self.node("Metrics", metrics), *notes]
        table = r.get("table") if full else None
        if table and table.get("rows"):
            rows = [[c if c is not None else "" for c in row["cells"]] for row in table["rows"][:12]]
            children.append(self.node("Table", table["columns"][:6], [row[:6] for row in rows]))
        recs = (r.get("recommendations") or []) if full else []
        if recs:
            children.append(self._recs_table(recs))
        overlays = r.get("overlays") or {}
        labels = {"fault_margin": "margins", "fault_current": "fault current", "placements": "banks",
                  "hosting_kw": "hosting", "losses": "losses", "n1_unserved": "unserved if it trips",
                  "unbalance": "unbalance", "thd": "distortion", "interruptions": "interruptions",
                  "coordination": "coordination", "arc_flash": "arc flash", "voltage_dip": "voltage dip",
                  "yearly_losses": "losses per year", "island": "island",
                  "delta_voltage": "voltage change", "voltage": "voltage", "loading": "loading"}  # fmt: skip
        shown = [n for n in labels if n in overlays]
        buttons: list[Ref | None] = [
            *(self.button(f"Map: {labels[n]}", f"Show the {n} overlay of study {sid}") for n in shown[:4]),
            self.button_3d(next(iter(shown), None), sid),
        ]
        for x in recs[:1]:
            edits = x.get("scenario", {}).get("edits") or []
            if edits:
                buttons.append(
                    self.button(
                        f"Try: {x['title'][:40]}",
                        f"What if, on feeder {code}: {x['title']} (scenario edits {edits})",
                    )
                )
        for i, x in enumerate(recs[:2]):
            ops = {e.get("op") for e in x.get("scenario", {}).get("edits") or []}
            if ops & APPLIABLE:
                buttons.append(self.button(f"Apply {i + 1} to the network", f"Apply recommendation {i + 1} of study {sid}",
                                           True))  # fmt: skip
        children.append(self.actions(*buttons))
        engine = r.get("engine") or {}
        sub = f"OpenDSS · {code} · " + ("converged" if engine.get("converged") else "NOT converged")
        if r.get("scenario_name") and "delta" in r:
            sub += f" · with {r['scenario_name']}"
        self.block(key or f"study:{sid}", self.card(title, children, sub))

    def _compare_studies(self, r: dict[str, Any]) -> None:
        """Side by side: one column per study, one row per figure the studies share."""
        studies = [d for d in r.get("studies", [])[:4] if d.get("status") == "done"]
        if not studies:
            return
        labels = {
            "min_voltage_pu": "Lowest voltage (pu)",
            "max_voltage_pu": "Highest voltage (pu)",
            "max_line_loading_pct": "Max line loading (%)",
            "max_transformer_loading_pct": "Max DT loading (%)",
            "substation_transformer_loading_pct": "Substation transformer loading (%)",
            "losses_kw": "Losses",
            "load_kw": "Load (kW)",
            "reverse_flow_kw": "Reverse flow (kW)",
            "violations": "Violations",
            "peak_after_kw": "Peak after (kW)",
            "containers": "Containers",
            "banks": "Capacitor banks",
            "min_hosting_kw": "Lowest hosting (kW)",
            "energy_losses_kwh": "Losses (kWh/day)",
            "cvr_energy_saving_pct": "CVR saving (%)",
            "head_current_unbalance_pct": "Current unbalance (%)",
            "max_thd_pct": "Highest THD (%)",
            "saifi": "SAIFI (/yr)",
            "saidi_h": "SAIDI (h/yr)",
            "ens_kwh": "Energy not supplied (kWh/yr)",
        }
        cols = [
            "",
            *[
                (d.get("scenario_name") or ", ".join(d.get("study_types") or []) or d["study_id"])[:24]
                for d in studies
            ],
        ]
        rows = []
        if any(d.get("input_revision") for d in studies):
            rows.append(["Feeder", *[d.get("feeder", "") for d in studies]])
            rows.append(
                ["Input revision", *[(d.get("input_revision") or "unavailable")[:12] for d in studies]]
            )
        for key, label in labels.items():
            vals = [(d.get("summary") or {}).get(key) for d in studies]
            if sum(v is not None for v in vals) >= 2:
                if key == "losses_kw":
                    vals = [loss_text(v) for v in vals]
                rows.append([label, *[("" if v is None else v) for v in vals]])
        children: list[Ref | None] = (
            [self.node("Table", cols, rows)]
            if rows
            else [self.node("Callout", "These studies share no figures to compare.", "info")]
        )
        buttons = [
            self.button(
                f"Map: {c[:18]}",
                f"Show the {d.get('primary_overlay') or 'voltage'} overlay of study {d['study_id']}",
            )
            for c, d in zip(cols[1:], studies, strict=False)
        ]
        children.append(self.actions(*buttons))
        self.block("study-compare", self.card("Study comparison", children, f"{len(studies)} studies"))

    def _web_search(self, r: dict[str, Any]) -> None:
        """All web searches of a turn as ONE collapsed sources line (merged, each URL once), not a card each."""
        seen = {s["url"] for s in self._web_sources}
        for hit in r.get("results", []):
            if hit.get("url") and hit["url"] not in seen and len(self._web_sources) < MAX_WEB_SOURCES:
                seen.add(hit["url"])
                self._web_sources.append(
                    {k: v for k, v in hit.items() if k in ("title", "url", "excerpt", "published") and v}
                )
        if query := r.get("query"):
            self._web_queries.append(query)
        if not self._web_sources:
            return
        via = {"tavily": "Tavily", "duckduckgo": "DuckDuckGo"}.get(r.get("provider", ""), r.get("provider"))
        searched = "; ".join(f"“{q}”" for q in dict.fromkeys(self._web_queries))
        label = f"Searched {searched}" + (f" via {via}" if via else "")
        self.block("web_search", self.node("Sources", list(self._web_sources), label))

    def _list_feeders(self, r: dict[str, Any]) -> None:
        feeders = r["feeders"][:15]
        if not feeders:
            return
        rows = [
            [f["code"], f["name"], f["transformers"], round(f["load_kva"]), f["length_km"]] for f in feeders
        ]
        top = feeders[:8]
        children = [
            self.node("Table", ["Feeder", "Name", "DTs", "kVA", "km"], rows, 0),
            self.node(
                "BarChart",
                "Connected load",
                [f["code"] for f in top],
                [round(f["load_kva"]) for f in top],
                "kVA",
            )
            if len(top) > 1
            else None,
        ]
        shown = f"showing {len(feeders)}" if r["count"] > len(feeders) else None
        self.block("list_feeders", self.card(f"{r['count']} feeder(s)", children, shown))

    def _feeder_summary(self, r: dict[str, Any]) -> None:
        f, s = r["feeder"], r["summary"]
        code = f["code"]
        devices = [
            [_DEVICE_LABELS[k], n] for k, n in s.get("devices", {}).items() if k in _DEVICE_LABELS and n
        ]
        children = [
            self.node(
                "Metrics",
                [
                    {"label": "DTs", "value": s["transformers"]},
                    {"label": "Connected", "value": round(s["connected_load_kva"]), "unit": "kVA"},
                    {"label": "Conductor", "value": round(s["conductor_length_m"] / 1000, 2), "unit": "km"},
                    {"label": "Open points", "value": s["open_points"]},
                ],
            ),
            self.node("Table", ["Device", "Count"], devices) if devices else None,
            self.actions(
                self.map_button("Map", code, "geo") if r.get("has_map", f.get("mode") == "geo") else None,
                self.map_button("Single-line", code, "schematic") if r.get("has_sld", True) else None,
                self.button("Validate", f"Validate feeder {code}"),
                self.button("Load flow", f"Run load flow on {code}"),
            ),
        ]
        self.block(
            f"feeder:{code}", self.card(f"{code} · {f['name']}", children, f"{f['status']} · {f['mode']}")
        )

    def _hierarchy_overview(self, r: dict[str, Any]) -> None:
        stations = sorted(r["substations"], key=lambda s: -s["feeders"])[:10]
        children = [
            self.node(
                "Metrics",
                [
                    {"label": "Sub-regions", "value": len(r["sub_regions"])},
                    {"label": "Substations", "value": len(r["substations"])},
                    {"label": "Feeders", "value": r["feeders"]},
                ],
            ),
            self.node(
                "Table",
                ["Substation", "Name", "Feeders"],
                [[s["code"], s["name"], s["feeders"]] for s in stations],
            )
            if stations
            else None,
        ]
        self.block("hierarchy_overview", self.card("Network hierarchy", children))

    def _similar_feeders(self, r: dict[str, Any]) -> None:
        rows = [[h["feeder"], h["title"]] for h in r["feeders"] if h.get("feeder")]
        if rows:
            self.block(
                "similar", self.card("Similar feeders", [self.node("Table", ["Feeder", "Design"], rows, 0)])
            )

    def _search_equipment(self, r: dict[str, Any]) -> None:
        rows = [
            [e["id"], e["kv"] or "", e["phases"] or "", e["amps"] or "", e["kva"] or ""] for e in r["items"]
        ]
        if rows:
            self.block(
                "equipment",
                self.card("Equipment", [self.node("Table", ["Equipment", "kV", "Phases", "A", "kVA"], rows)]),
            )

    def _recommend_equipment(self, r: dict[str, Any]) -> None:
        rows = [[x["id"], x["reason"]] for x in r["recommendations"]]
        if rows:
            self.block(
                "recommend",
                self.card("Recommended equipment", [self.node("Table", ["Equipment", "Why"], rows)]),
            )
