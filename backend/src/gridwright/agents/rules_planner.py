"""Deterministic planner: understands common planning commands without an LLM.

It is used when no OpenRouter key is configured, as the offline fallback when the LLM is unavailable, and
as the baseline in agent evaluations. It calls exactly the same tools as the LLM agents.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from gridwright.agents import commands, study_table
from gridwright.agents.followups import study_brief, study_followups
from gridwright.agents.narrate import run_step
from gridwright.agents.study_capacity import current_case, isolation_note, thermal_margin
from gridwright.agents.tools import ToolContext, execute
from gridwright.analysis.loadflow import loss_percent, loss_text
from gridwright.domain.enums import HierarchyLevel

_CREATE = (
    r"(?:create|add|make|build|design|draw|plan|generate|set up|setup)"  # not "new": it appears in names
)
PRONOUN = re.compile(
    r"^(?:this|that|the|it|its|here|there)(?:\s+(?:feeder|one|substation|place|area|network))?$",
    re.IGNORECASE,
)
_STOP = (
    r"(?=\s*(?:,|\.|;|\bto\b|\btowards\b|\bwith\b|\bhaving\b|\busing\b|\band\b|\blike\b|\btie\b|\bfor\b|"
    r"\bconnectivity\b|\bschematic\b|\bgeo\b|\bunderground\b|\boverhead\b|\bnamed\b|\bcalled\b|\bat\s+\d|$))"
)


@dataclass
class PlannedReply:
    text: str
    suggestions: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)


def _num(pattern: str, text: str) -> float | None:
    m = re.search(pattern, text, re.IGNORECASE)
    return float(m.group(1)) if m else None


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip(" .,'\"")).strip()


def parse_feeder_brief(text: str) -> dict[str, Any]:
    t = " " + text.strip() + " "
    brief: dict[str, Any] = {}
    if m := re.search(
        r"\btie(?:d)?\s*(?:it\s*)?(?:to|with)\s+(?:the\s+)?(?:feeder\s+)?(.+?)(?=\s*(?:,|\.|\band\b|\bwith\b|$))",
        t,
        re.IGNORECASE,
    ):
        brief["tie_to_feeder"] = _clean(m.group(1))
        t = t[: m.start()] + " " + t[m.end() :]
    if m := re.search(
        r"\b(?:like|similar to)\s+(?:feeder\s+)?(.+?)(?=\s+(?:but|for|with|,)|\s*$)", t, re.IGNORECASE
    ):
        brief["like_feeder"] = _clean(m.group(1))
        t = t[: m.start()] + " " + t[m.end() :]
    if m := re.search(r"\b(?:named|called)\s+['\"]?(.+?)['\"]?" + _STOP, t, re.IGNORECASE):
        brief["name"] = _clean(m.group(1)).upper()
    if (
        m := re.search(
            r"\b(?:from|fed from|out of)\s+(?:the\s+)?(?:substation\s+)?(.+?)" + _STOP, t, re.IGNORECASE
        )
    ) or (
        m := re.search(r"\bat\s+(?:the\s+)?(.+?(?:grid|substation|sstn|s/stn).*?)" + _STOP, t, re.IGNORECASE)
    ):
        brief["substation"] = _clean(m.group(1))
    start = re.search(r"\b(?:at|in|near|around)\s+(?!\d)(.+?)" + _STOP, t, re.IGNORECASE)
    if "substation" not in brief and start and not PRONOUN.match(_clean(start.group(1))):
        brief["start_query"] = _clean(start.group(1))
    if m := re.search(r"\b(?:to|towards|till|up to|upto)\s+(?!tie)(.+?)" + _STOP, t, re.IGNORECASE):
        dest = _clean(m.group(1))
        if dest and not re.fullmatch(r"\d+.*", dest) and not PRONOUN.match(dest):
            brief["destination_query"] = dest
    if v := _num(
        r"(\d+)\s*(?:x\s*)?(?:nos?\.?\s*)?(?:single[- ]phase|1[- ]?p(?:h|hase)?|three[- ]phase|3[- ]?p(?:h|hase)?)?"
        r"\s*(?:\d+(?:\.\d+)?\s*kva\s*)?(?:dts?|transformers?|distribution transformers?|xmers?)\b",
        t,
    ):
        brief["dt_count"] = int(v)
    if v := _num(r"(\d+(?:\.\d+)?)\s*kva\s*(?:dts?|transformers?|xmers?)", t):
        brief["dt_kva"] = v
    if v := _num(r"(\d+)\s*rmus?\b", t):
        brief["rmu_count"] = int(v)
    if m := re.search(
        r"(\d+(?:\.\d+)?)\s*(mw|mva|kw|kva)\b(?!\s*(?:dts?|transformers?|xmers?))", t, re.IGNORECASE
    ):
        value, unit = float(m.group(1)), m.group(2).lower()
        brief["target_load_kva"] = value * 1000 if unit in ("mw", "mva") else value
    if m := re.search(r"(\d+(?:\.\d+)?)\s*(km|m)\b\s*(?:long|trunk|length|route)?", t, re.IGNORECASE):
        brief["trunk_length_m"] = float(m.group(1)) * (1000 if m.group(2).lower() == "km" else 1)
    lowered = t.lower()
    if re.search(r"connectivity|schematic|single[- ]line|\bsld\b|without (?:the )?map|no geo", lowered):
        brief["mode"] = "schematic"
    kva_between = r"(?:\s+\d+(?:\.\d+)?\s*kva)?\s+"
    if re.search(
        rf"(?:three[- ]phase|3[- ]?p(?:h|hase)?){kva_between}(?:dts?|transformers?|xmers?)|\b3p\b", lowered
    ):
        brief["dt_strategy"] = "three_phase"
    elif re.search(r"single[- ]phase|1[- ]?p\b|hvds", lowered):
        brief["dt_strategy"] = "hvds_1p"
    elif brief.get("dt_kva", 0) > 50:  # single-phase DTs in the library stop at 50 kVA
        brief["dt_strategy"] = "three_phase"
    if re.search(r"overhead|\boh\b|\bline\b", lowered):
        brief["construction"] = "overhead"
    return brief


def _level_of(word: str) -> str:
    """Hierarchy level a word names (old names included)."""
    w = word.lower()
    if "station" in w:
        return "substation"
    if w == "feeder":
        return "feeder"
    return "sub_region" if "div" in w or w.startswith("sub") else "region"


def parse_hierarchy(text: str) -> list[dict[str, Any]]:
    """'Create region EAST, sub-region HILLTOP and substation X at 28.71, 77.25'.

    The older words circle (region), division and sub-division (sub-region) are understood too."""
    pattern = re.compile(
        r"\b(circle|sub[- ]?region|region|sub[- ]?division|division|sub[- ]?station|substation)\s+(?:named\s+|called\s+)?"
        r"([A-Za-z0-9][A-Za-z0-9 ./&\-]*?)(?=\s*(?:,|;|\band\b|\bunder\b|\bin\b|\bat\b|\bwith\b|\(|$))",
        re.IGNORECASE,
    )
    items: list[dict[str, Any]] = []
    for m in pattern.finditer(text):
        if re.search(r"\b(?:under|in|inside|within)\s+$", text[: m.start()], re.IGNORECASE):
            continue  # "under region EAST" names a parent, not a new element
        word = m.group(1).lower()
        level = _level_of(word)
        name = _clean(m.group(2))
        ratio = re.search(r"\s+(\d+(?:\.\d+)?)\s*/\s*\d+(?:\.\d+)?\s*kv\b.*$", name, re.IGNORECASE)
        primary_kv = float(ratio.group(1)) if ratio else None
        if ratio:
            name = name[: ratio.start()].strip()
        tail = text[m.end() : m.end() + 60]
        item: dict[str, Any] = {"level": level, "name": name}
        if level == "substation" and (
            place := re.match(r"(?:at|near|in|around)\s+(.+)", name, re.IGNORECASE)
        ):
            # "create a substation at Linden, Fairview": the text is a location, the name is derived from it
            item = {"level": level, "name": None, "location_query": _clean(place.group(1))}
        if primary_kv and level == "substation":
            item["voltage_primary_kv"] = primary_kv
        if c := re.match(r"\s*(?:at|@|location)?\s*\(?\s*(-?\d{1,2}\.\d+)\s*[, ]\s*(-?\d{2,3}\.\d+)", tail):
            lat, lon = float(c.group(1)), float(c.group(2))
            if abs(lat) > abs(lon):
                lat, lon = lon, lat
            item["lat"], item["lon"] = lat, lon
        elif level == "substation" and (
            p := re.match(r"\s*at\s+([A-Za-z][A-Za-z ]+?)(?=\s*(?:,|\.|$))", tail)
        ):
            item["location_query"] = p.group(1)
        if v := re.match(r".*?(\d+)\s*/\s*11\s*kv", tail, re.IGNORECASE):
            item["voltage_primary_kv"] = float(v.group(1))
        items.append(item)
    parent_key = {"sub_region": "region", "substation": "sub_region"}
    explicit = re.findall(
        r"\b(?:under|in)\s+(circle|sub[- ]?region|region|sub[- ]?division|division)\s+([A-Za-z0-9 \-]+?)(?=\s*(?:,|\.|$|\bat\b))",
        text,
        re.IGNORECASE,
    )
    for i, item in enumerate(items):
        needed = parent_key.get(item["level"])
        if not needed:
            continue
        previous = next((p for p in reversed(items[:i]) if p["level"] == needed), None)
        if previous:
            item["parent_name"] = previous["name"]
        for lvl, name in explicit:
            if _level_of(lvl) == needed:
                item["parent_name"] = _clean(name)
    return items


async def _suggestions(ctx: ToolContext) -> list[str]:
    """Things to try, with names of this network: its substation with the most feeders and one of them."""
    h = await ctx.services.hierarchy.get()
    if not h.feeders:
        return ["Create a connectivity-only feeder with 6 DTs", "/help"]
    count = Counter(f.substation_code for f in h.feeders)
    feeder = max(h.feeders, key=lambda f: count[f.substation_code])
    name = next((s.name for s in h.substations if s.code == feeder.substation_code), feeder.substation_code)
    return [
        f"Create a feeder from {name} with 12 DTs",
        f"Create a connectivity-only feeder from {name} with 6 DTs",
        f"List feeders of {name}",
        f"Validate feeder {feeder.code}",
    ]


class RulePlanner:
    async def reply(self, ctx: ToolContext, text: str) -> PlannedReply:
        t = text.strip()
        low = t.lower()
        steps: list[dict[str, Any]] = []

        async def call(tool_name: str, /, **args: Any) -> dict[str, Any]:
            result, step = await run_step(
                ctx, "planner", tool_name, args, lambda: execute(ctx, tool_name, args)
            )
            steps.append(step)
            return result

        def done(message: str, suggestions: list[str] | None = None) -> PlannedReply:
            return PlannedReply(message, suggestions or [], steps)

        if t.startswith("/"):
            return await self._command(ctx, t, call, done)

        if re.fullmatch(r"(hi|hello|hey|help|what can you do\??|namaste)[!. ]*", low):
            ctx.ui.feeder_form()
            return done(
                "I design and check distribution networks and run OpenDSS studies on them: power flow, what-ifs (PV, "
                "batteries, EV chargers, load growth), capacitors, protection and coordination, arc flash, "
                "reliability, harmonics, batteries, a year of energy, microgrids and motor starting. Ask in words, "
                "or type **/** for commands (/help lists them).",
                ["/help", *(await _suggestions(ctx))[:2], "/powerflow"],
            )

        if re.search(r"\bundo\b", low):
            r = await call("undo_last_change", feeder=_feeder_ref(t))
            return done(_err(r) or f"Undid the last change on **{r.get('feeder_code')}**.")

        if m := _OVERLAY.search(t):  # the "Map: ..." and "See in 3D" buttons of the study cards
            args = {
                "study_id": m.group(2),
                "overlay": m.group(1).lower(),
                "view": "3d" if m.group(3) else None,
            }
            r = await call("show_study_overlay", **args)
            return done(_err(r) or _overlay_answer(r, args))

        feeder_words = re.search(r"\bfeeders?\b|\bnetwork\b|\bline\b", low)
        if m := re.search(
            r"\b(?:assign|move|attach|link|put|connect)\s+(?:the\s+)?(substation|feeder|sub[- ]?region|sub[- ]?division|division)\s+"
            r"(.+?)\s+(?:to|under|into|in)\s+(?:the\s+)?(?:sub[- ]?region|sub[- ]?division|substation|division|region|circle)?\s*(.+?)\s*$",
            t,
            re.IGNORECASE,
        ):
            level = _level_of(m.group(1))
            r = await call(
                "update_hierarchy_element",
                level=level,
                code=_clean(m.group(2)),
                parent_code=_clean(m.group(3)),
            )
            if "error" in r:
                return done(_err(r))
            u = r["updated"]
            parent = next((v for k, v in u.items() if k.endswith("_code") and k != "code"), "")
            return done(f"Moved {level.replace('_', '-')} **{u['code']}** ({u['name']}) under **{parent}**.")

        study = _study_intent(t, low)
        if study is not None:
            tool_name, args = study
            last = ctx.thread.entities.get("last_study") or {}
            if tool_name == "study_table" and last.get("what_if") and study_table.ABOUT_SCENARIO.search(t):
                args = {**args, "study_id": last["study_id"]}
            # before the loose "move ... to" hierarchy rule: "which laterals should move?" is a study question
            if "study_id" in args or "study_ids" in args:
                r = await call(tool_name, **args)
            else:
                r = await call(tool_name, feeder=_feeder_ref(t), **args)
            if tool_name == "study_table":
                if "error" not in r:
                    changed = " The network was changed after this study ran."
                    return done(
                        study_table.answer(r) + (changed if r.get("network_state") == "changed" else "")
                    )
                if not re.search(_LOAD_FLOW, low):  # else the built-in load flow below still answers
                    return done(_err(r))
            else:
                return done(
                    _err(r) or _study_answer(r),
                    study_followups(study_brief(r), t) if "error" not in r else [],
                )

        if re.search(r"\b(?:move|assign|attach|shift|transfer|relocate|reassign)\b", low):
            # Loose phrasing ("FDR-11KV-900001 move to Linden"): never create anything; resolve or ask.
            code = _FEEDER_CODE.search(t)
            target_match = re.search(r"\b(?:to|under|into)\s+(.+?)\s*[.?!]*$", t, re.IGNORECASE)
            target_text = _clean(target_match.group(1)) if target_match else ""
            target_text = re.sub(
                r"^(?:the\s+)?(?:substation|grid|ss)\s+", "", target_text, flags=re.IGNORECASE
            )
            subject = code.group(0).upper() if code else (ctx.thread.entities.get("active_feeder") or "")
            if subject and target_text and not PRONOUN.match(target_text):
                r = await call(
                    "update_hierarchy_element", level="feeder", code=subject, parent_code=target_text
                )
                if "error" not in r:
                    u = r["updated"]
                    return done(
                        f"Moved feeder **{u['code']}** ({u['name']}) under substation **{u['substation_code']}**."
                    )
            h = await ctx.services.hierarchy.get()
            stations = [s.name for s in h.substations if s.code != "UNASSIGNED"][-3:]
            who = f"feeder {subject}" if subject else "the feeder"
            return done(
                f"Which substation should {who} move to? Name it, for example "
                f"'move feeder {subject or '<code>'} to substation {stations[-1] if stations else '<name>'}'.",
                [f"Move feeder {subject} to substation {name}" for name in stations] if subject else [],
            )

        if m := re.search(
            r"\bset (?:the )?location of (?:substation\s+)?(.+?)\s+(?:to|at)\s+(.+?)\s*$", t, re.IGNORECASE
        ):
            r = await call(
                "update_hierarchy_element",
                level="substation",
                code=_clean(m.group(1)),
                location_query=_clean(m.group(2)),
            )
            return done(_err(r) or f"Substation **{r['updated']['code']}** now sits at {m.group(2)}.")

        if (
            re.search(rf"\b{_CREATE}\b", low)
            and re.search(
                r"\b(circle|division|(?:sub[- ]?)?region|sub[- ]?division|substation|sub-station)\b", low
            )
            and not re.search(r"\bfeeders?\b", low)
        ):
            return await self._hierarchy(ctx, t, call, done)

        if re.search(rf"\b{_CREATE}\b", low) and feeder_words:
            brief = parse_feeder_brief(t)
            located = {"substation", "start_query", "destination_query"} & brief.keys()
            if not located and brief.get("mode") != "schematic":
                ctx.ui.feeder_form()
                return done(
                    "Where should the new feeder go? Name a substation or a place (for example 'at Linden, "
                    "Fairview'), or ask for a connectivity-only (schematic) design. The substation is optional; "
                    "the feeder can be attached to one later.",
                    (await _suggestions(ctx))[:2],
                )
            place = brief.get("destination_query") or brief.get("start_query") or "NEW FEEDER"
            brief.setdefault("name", place.upper()[:60])
            r = await call("create_feeder", **brief)
            if "error" in r:
                return done(f"I could not create the feeder: {r['error']}")
            return done(
                _feeder_created(r),
                [
                    f"Validate {r['feeder']}",
                    f"Show {r['feeder']} as schematic",
                    f"Run load flow on {r['feeder']}",
                ],
            )

        if re.search(r"\bhierarch(y|ies)\b", low) and re.search(
            r"\b(overview|show|list|structure|tree|summary|summari[sz]e|display|see|view)\b", low
        ):
            r = await call("hierarchy_overview")
            return done(
                _hierarchy_overview(r),
                ["List the feeders", "Create a substation at ", "Validate the active feeder"],
            )

        if _CLEARANCE.search(low):
            r = await call("check_clearances", feeder=_feeder_ref(t))
            return done(_err(r) or _clearances(r), [] if "error" in r else [f"Validate {r['feeder']}"])

        is_question = re.match(r"(what|why|how|explain|tell me|define|which rule|what's)\b", low) is not None
        if is_question and not _FEEDER_CODE.search(t) and not re.search(r"\bfeeders\b", low):
            r = await call("search_knowledge", query=t)
            hits = r.get("results", [])
            if hits:
                top = "\n".join(f"- **{x['title']}**: {x['text'][:260]}" for x in hits[:3])
                return done(f"Here is what I found:\n\n{top}")

        if re.search(r"\b(validate|check|verify|audit)\b", low):
            r = await call("validate_feeder", feeder=_feeder_ref(t))
            return done(
                _err(r) or _validation(r), [f"Fix {r.get('feeder', '')}".strip()] if r.get("findings") else []
            )

        if re.search(r"\b(fix|repair|correct|resolve)\b", low):
            r = await call("auto_fix", feeder=_feeder_ref(t))
            if "error" in r:
                return done(_err(r))
            v = await call("validate_feeder", feeder=r.get("feeder"))
            prefix = (
                "Applied the automatic fixes." if r.get("applied") else "No automatic fixes were available."
            )
            return done(prefix + "\n\n" + (_err(v) or _validation(v)))

        if re.search(_LOAD_FLOW, low):
            r = await call("run_load_flow", feeder=_feeder_ref(t))
            return done(
                _err(r)
                or (
                    f"Load flow on **{r['feeder']}** ({'converged' if r['converged'] else 'did not converge'}): "
                    f"lowest voltage {r['min_voltage_pu']:.3f} pu ({r['max_voltage_drop_pct']:.2f} % drop), "
                    f"highest current {r['max_current_a']} A, losses {loss_text(r['losses_kw'])} "
                    f"({loss_percent(r['losses_pct'])}) for {r['load_kw']} kW of load."
                )
            )

        if re.search(
            r"\b(schematic|single[- ]line|sld|geo view|map view|on the map|3[- ]?d)\b", low
        ) and re.search(r"\b(show|switch|view|open|display)\b", low):
            view = "3d" if re.search(r"\b3[- ]?d\b", low) else "geo"
            if re.search(r"schematic|single[- ]line|sld", low):
                view = "schematic"
            r = await call("change_view", view=view, feeder=_feeder_ref(t))
            where = "3D" if view == "3d" else f"{view} view"
            return done(_err(r) or f"Showing **{r['feeder']}** in {where}.")

        if m := re.search(
            r"\b(open|close)\s+(?:the\s+)?(switch|breaker|fuse)\s+([A-Za-z0-9:_\-]+)", t, re.IGNORECASE
        ):
            state = "open" if m.group(1).lower() == "open" else "closed"
            r = await call(
                "set_switch",
                feeder=_feeder_ref(t[m.end() :]) or None,
                device_id=m.group(3),
                state=state,
                device_type=m.group(2).lower(),
            )
            return done(_err(r) or f"{m.group(2).capitalize()} {m.group(3)} is now {state}.")

        if re.search(r"\b(delete|remove)\b", low) and re.search(r"\bfeeder\b", low):
            r = await call("delete_feeder", feeder=_feeder_ref(t))
            if r.get("status") == "awaiting_approval":
                return done(
                    "Deleting a feeder cannot be undone. Approve the action in the card below to continue."
                )
            return done(_err(r) or f"Deleted {r.get('deleted')}.")

        if re.search(r"\b(export|download)\b", low):
            ref = _feeder_ref(t)
            r = await call("export_nahb", feeders=[ref] if ref else None)
            return done(_err(r) or "Your .nahb file is ready to download.")

        if m := re.match(r"\s*remember(?: that)?\s+(.+)", t, re.IGNORECASE):
            await call("remember", fact=m.group(1))
            return done("Noted. I will keep that in mind for future designs.")

        if re.search(r"\b(list|which|how many|show all|show me all|all feeders)\b", low) and re.search(
            r"feeders?", low
        ):
            station = re.search(
                r"\b(?:of|from|at|under|in)\s+(?:substation\s+)?(.+?)(?=\s+with|\s+having|\?|$)",
                t,
                re.IGNORECASE,
            )
            minimum = _num(r"(?:more than|over|above|>)\s*(\d+)\s*(?:dts?|transformers?)", t)
            args = {}
            if station:
                target = _clean(station.group(1))
                hits = await ctx.services.hierarchy.search(target, limit=1)
                if hits and hits[0].level.value == "sub_region":
                    args["sub_region"] = target
                else:
                    args["substation"] = target
            if minimum is not None:
                args["min_transformers"] = int(minimum)
            r = await call("list_feeders", **args)
            if "error" in r:
                return done(_err(r))
            codes = ", ".join(f"**{f['code']}**" for f in r["feeders"][:15])  # details are in the table card
            return done(f"Found {r['count']} feeder(s): {codes}." if r["count"] else "No feeders match.")

        if re.search(r"\b(show|open|zoom|summary|summarise|summarize|details|about|info)\b", low):
            ref = _feeder_ref(t)
            if ref or ctx.thread.entities.get("active_feeder"):
                r = await call("feeder_summary", feeder=ref)
                if "error" not in r:
                    s, f = r["summary"], r["feeder"]
                    return done(
                        f"**{f['code']} {f['name']}** ({f['status']}, {f['mode']}): {s['transformers']} DTs, "
                        f"{s['sections']} sections, {s['conductor_length_m'] / 1000:.2f} km of conductor, "
                        f"{s['connected_load_kva']:.0f} kVA connected, {s['open_points']} open point(s)."
                    )

        r = await call("search_knowledge", query=t)
        results = r.get("results", [])
        if not results:
            return done("I did not understand that. Try one of these:", await _suggestions(ctx))
        top = "\n".join(f"- **{x['title']}**: {x['text'][:220]}" for x in results[:3])
        return done(f"Here is what I found:\n\n{top}", (await _suggestions(ctx))[:2])

    async def _hierarchy(self, ctx: ToolContext, text: str, call: Any, done: Any) -> PlannedReply:
        items = parse_hierarchy(text)
        if not items:
            return done("Tell me the level and name, e.g. 'create region EAST'.")
        created: list[str] = []
        last_entity: tuple[str, dict[str, Any]] | None = None
        codes: dict[str, str] = {}
        for item in items:
            args: dict[str, Any] = {k: v for k, v in item.items() if k not in ("parent_name",)}
            parent = item.get("parent_name")
            if parent:
                parent_level = {
                    "sub_region": "region",
                    "substation": "sub_region",
                }[item["level"]]
                code = codes.get(parent)
                if code is None:
                    hits = await ctx.services.hierarchy.search(
                        parent, level=HierarchyLevel(parent_level), limit=1
                    )
                    code = hits[0].code if hits else parent.upper().replace(" ", "_")
                args["parent_code"] = code
            r = await call("create_hierarchy_element", **args)
            if "error" in r:
                label = item.get("name") or item.get("location_query") or ""
                return done("\n".join([*created, f"Could not create {item['level']} {label}: {r['error']}"]))
            entity = r["created"]
            last_entity = (item["level"], entity)
            codes[item.get("name") or entity["name"]] = entity["code"]
            where = (
                f" at {entity['location'][1]:.5f}, {entity['location'][0]:.5f}"
                if entity.get("location")
                else ""
            )
            level_label = item["level"].replace("_", "-")
            if r.get("existed"):
                created.append(
                    f"{level_label.capitalize()} **{entity['code']}** ({entity['name']}) already exists{where}"
                )
                notes = [n for n in r.get("notes", []) if "already exists" not in n]
            else:
                created.append(f"Created {level_label} **{entity['code']}** ({entity['name']}){where}")
                notes = r.get("notes", [])
            created += [f"   - {note}" for note in notes]  # nested under the item above
        hint: list[str] = []
        if last_entity and last_entity[0] == "substation":
            entity_name = last_entity[1]["name"]
            hint.append(f"Create a feeder from {entity_name} with 20 DTs")
            if not last_entity[1].get("location"):
                hint.insert(0, f"Set the location of substation {entity_name} to ")
            if last_entity[1].get("sub_region_code") == "UNASSIGNED":
                hint.append(f"Assign substation {entity_name} to sub-region ")
        return done("\n".join(c if c.startswith(" ") else f"- {c}" for c in created), hint)

    async def _command(self, ctx: ToolContext, text: str, call: Any, done: Any) -> PlannedReply:
        """``/name args``: run the tool directly (agents/commands.py)."""
        name, args = commands.parse(text)
        if name in ("help", "?", ""):
            return done(commands.help_text(args.words[0] if args.words else None), ["/powerflow", "/pv 1MW ",
                                                                                     "/coordination"])  # fmt: skip
        cmd, plan, error = commands.plan(text)
        if error or plan is None:
            return done(error or "Type /help for the list.", ["/help"])
        if isinstance(plan, str):  # a sentence the planner already answers
            return await self.reply(ctx, plan)
        tool, targs = plan
        if tool == "info":
            from gridwright.agents.command_info import render

            topic = targs["topic"]
            if topic == "new":
                return done("Starting a new chat.", [])  # the browser starts it (composer handles /new)
            nxt = {"features": ["/studies", "/examples", "/status"], "status": ["/version", "/model", "/features"],
                   "studies": ["/powerflow", "/scenarios", "/examples studies"], "context": ["/features"], "usage": ["/model", "/status", "/tools"],
                   "scenarios": ["/pv 1MW ", "/load +20%", "/studies"]}.get(topic, ["/features", "/help"])  # fmt: skip
            return done(await render(topic, ctx, targs.get("words") or []), nxt)
        if tool == "clear_overlay":
            await ctx.act({"type": "clear_overlay"})
            return done("Cleared the study colours from the map.")
        if tool in ("run_study", "what_if"):
            targs.setdefault("feeder", None)
            if targs.get("substation"):
                targs.pop("feeder", None)
        r = await call(tool, **{k: v for k, v in targs.items() if v is not None})
        if "error" in r:
            return done(_err(r), [f"/help {cmd.name}"] if cmd else ["/help"])
        if tool == "compare_studies":
            return done(_compare_answer(r))
        if tool == "show_study_overlay":
            return done(_overlay_answer(r, targs))
        return done(_study_answer(r), study_followups(study_brief(r), text))


_LOAD_FLOW = r"load ?flow|voltage drop|losses|loading"
_OVERLAY = re.compile(r"\bshow (?:the )?(\w+) overlay of study (st_\w+)( in 3d)?", re.IGNORECASE)


def _overlay_answer(r: dict[str, Any], args: dict[str, Any]) -> str:
    name = str(r.get("shown") or "overlay").replace("_", " ")
    text = f"Showing the {name} of study {args['study_id']} {'in 3D' if args.get('view') == '3d' else 'on the map'}."
    if r.get("network_state") == "changed":
        text += " It is an earlier result: the network was changed after it ran."
    return text


def _hierarchy_overview(r: dict[str, Any]) -> str:
    """The hierarchy_overview tool output as a short markdown summary."""
    if "error" in r:
        return str(r["error"])
    subs = r.get("substations", [])
    lines = [
        f"**{len(r.get('regions', []))}** region(s), **{len(r.get('sub_regions', []))}** sub-region(s), "
        f"**{len(subs)}** substation(s), "
        f"**{r.get('feeders', 0)}** feeder(s).",
    ]
    unplaced = [s["name"] for s in subs if not s.get("has_location")]
    if unplaced:
        lines.append(f"\nNot on the map yet: {', '.join(unplaced[:5])}{' …' if len(unplaced) > 5 else ''}.")
    return "\n".join(lines)


_FEEDER_CODE = re.compile(r"\b[A-Z0-9]{2,6}-\d{1,3}(?:\.\d+)?KV-\d{4,6}\b", re.IGNORECASE)


def _feeder_ref(text: str) -> str | None:
    if m := _FEEDER_CODE.search(text):
        return m.group(0).upper()
    m = re.search(
        r"\bfeeder\s+([A-Za-z0-9][A-Za-z0-9 \-/.]*?)(?=\s*(?:\?|,|\.|$|\band\b|\bwith\b|\bas\b|\bon\b))",
        text,
        re.IGNORECASE,
    )
    pointer = m and re.search(
        r"\b(this|that|the|our|my|same|current|active|selected)\s+feeder\s*$",
        text[: m.start(1)],
        re.IGNORECASE,
    )
    if m and not pointer and m.group(1).lower() not in ("it", "this", "that", "the"):
        return _clean(m.group(1))
    m = re.search(r"\b(?:on|of|for)\s+([A-Z][A-Z0-9 \-]{3,})\b", text)
    return _clean(m.group(1)) if m else None


def _err(result: dict[str, Any]) -> str:
    return f"Sorry, {result['error'][0].lower()}{result['error'][1:]}" if result.get("error") else ""


def _validation(r: dict[str, Any]) -> str:
    """One line; the findings themselves are shown in the validation card."""
    counts = r["counts"]
    rules = sorted({f["rule"] for f in r["findings"] if f["severity"] == "error"})
    return (
        f"**{r['feeder']}** {'passes' if r['passed'] else 'fails'} validation: {counts['error']} error(s), "
        f"{counts['warning']} warning(s), {counts['info']} note(s)."
        + (f" Errors from {', '.join(rules)}." if rules else "")
    )


_CLEARANCE = re.compile(
    r"(?<!fault )\bclearances?\b(?! time)|\bpole heights?\b"
    r"|\b(?:conductors?|wires?|lines?)\b.*\b(?:high enough|too low)\b"
    r"|\b(?:how far|how close|too close|far enough)\b.*\b(?:conductors?|wires?|lines?)\b.*"
    r"\b(?:ground|railways?|buildings?|houses?|roofs?)\b"
)


def _clearances(r: dict[str, Any]) -> str:
    if not r["spans_checked"]:
        return f"**{r['feeder']}** has no overhead lines on the map, so there is nothing to check."
    head = (
        f"**{r['feeder']}**: {r['spans_checked']} spans checked with their conductors at the greatest sag. "
    )
    if not r["findings"]:
        text = head + "All are far enough from the ground"
        return text + (
            " and from buildings." if r["streets_and_buildings_known"] else ". Buildings are not known."
        )
    lines = [head + f"{r['findings']} places are too close:"]
    for rule in r["rules"]:
        lines.append(f"- {rule['rule']}: {rule['findings']}")
        for w in rule["worst"][:1]:
            lines[-1] += f". Worst: {w['distance']} ({w['where']})"
            lines[-1] += f". {w['would_help'][0]}" if w.get("would_help") else ""
    lines.append(
        "\nThe 3D view lists them all. Poles, heights and buildings are partly assumed: a finding says where to look."
    )
    return "\n".join(lines)


def _feeder_created(r: dict[str, Any]) -> str:
    s, v, boq = r["summary"], r["validation"], r["bill_of_quantities"]
    counts = v["counts"]
    cond = ", ".join(f"{k} {m / 1000:.2f} km" for k, m in boq["conductor_m"].items())
    lines = [
        f"Created draft feeder **{r['feeder']} {r['name']}** ({r['mode']}).",
        f"- {s['transformers']} transformers, {s['sections']} sections, {s['connected_load_kva']:.0f} kVA connected",
        f"- Conductors: {cond}",
        f"- Validation: {'passed' if v['passed'] else 'failed'} ({counts['error']} errors, {counts['warning']} warnings)",
    ]
    if r.get("route"):
        route = r["route"]
        lines.append(
            f"- Route: {route['distance_m'] / 1000:.2f} km along {'roads' if route['source'] == 'osrm' else 'a straight line'}"
            + (f" ({route['warning']})" if route.get("warning") else "")
        )
    lines += [f"- Note: {w}" for w in r.get("warnings", [])]
    return "\n".join(lines)


# ------------------------------------------------------------------ engineering studies (Gridwright Study service)
_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(mw|kw)\b", re.IGNORECASE)
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*(%|percent|per cent)", re.IGNORECASE)
_PLACE = re.compile(
    r"\b(?:at|in|near|on)\s+([A-Za-z][\w .'-]{2,60}?)\s*(?:[?.,!;:]|$|\s[-\u2013\u2014]\s|"
    r"\b(?:are|is|will|would|what|how|does|do|can|could|and|then|which|where|check|with|without|using)\b|"
    r"\bfeeder\b|\bon feeder\b)"
)


# A what-if question that also asks an engineering question runs that study on the changed network as well.
_EXTRA_STUDIES: tuple[tuple[str, str], ...] = (
    ("protection_adequacy", r"\b(breakers?|fuses?|reclosers?|protecti\w*|fault|short.?circuit|switchgear)\b"),
    ("harmonics", r"\b(harmonics?|thd|distortion|power quality|resonan\w*)\b"),
    ("capacitor_placement", r"\bcapacitors?\b.*\b(where|best|place|placement|locations?|install)\b|"
                            r"\b(where|best|place|install)\b.*\bcapacitors?\b"),
    ("losses_energy", r"energy loss|losses over|daily loss|kwh (lost|loss)|loss(es)? (per|in a|over the) day"),
    ("reliability", r"\b(reliability|saifi|saidi|caidi|interruptions?)\b"),
    ("unbalance", r"\b(unbalance|imbalance|unbalanced|phase balanc\w*)\b"),
    ("contingency_n1", r"\bn-1\b|contingenc"),
    ("hosting_capacity", r"hosting capacity|how much (more )?(pv|solar|der)"),
    ("voltage_regulation", r"\b(cvr|tap chang\w*|regulators?)\b"),
    ("yearly_energy", r"\b8760\b|annual (energy|loss)|yearly (energy|loss)|loss(es)? (per|a|over the) year"),
)  # fmt: skip


def _with_studies(args: dict[str, Any], low: str, first: str) -> dict[str, Any]:
    base = args.get("studies") or [first]
    extra = [k for k, rx in _EXTRA_STUDIES if re.search(rx, low) and k not in base]
    if extra or "studies" in args:
        args["studies"] = [*base, *extra]
    return args


def _study_intent(text: str, low: str) -> tuple[str, dict[str, Any]] | None:
    """Deterministic routing of the common what-if questions to the study tools."""
    der = re.search(r"\b(pv|solar|photovoltaic|battery|bess|storage|generator|genset|dg)\b", low)
    size = _SIZE.search(text)
    if der and size and re.search(r"\b(add|install|connect|attach|put|what if|integrat)", low):
        kw = float(size.group(1)) * (1000 if size.group(2).lower() == "mw" else 1)
        word = der.group(1)
        kind = "bess" if word in ("battery", "bess", "storage") else "generator" if word in (
            "generator", "genset", "dg") else "pv"  # fmt: skip
        place = _PLACE.search(text[size.end() :]) or _PLACE.search(text)
        at: dict[str, Any] = {"place": {"label": place.group(1).strip()}} if place else {"feeder": True}
        if not place:
            return None  # where to connect is needed; let the model or the user say
        edit: dict[str, Any] = {"op": "add_der", "kind": kind, "kw": kw, "at": at}
        label = {"pv": "PV", "bess": "battery", "generator": "generator"}[kind]
        scenario = {"name": f"{kw:g} kW {label} at {at['place']['label']}", "edits": [edit]}
        return "what_if", _with_studies({"scenario": scenario}, low, "der_impact")
    ev = re.search(r"\b(ev|evs|electric vehicles?|e-?rickshaws?)\b", low)
    if ev and re.search(r"\b(add|install|connect|charg|put|what if|new)", low):
        count = re.search(r"(\d+)\s*(?:ev|evs|electric vehicle|e-?rickshaw)s?\b(?:\s*(?:chargers?|charging points?))?",
                          low)  # fmt: skip
        each = re.search(r"(?:of|@|x|\u00d7)\s*(\d+(?:\.\d+)?)\s*kw", low)
        size = _SIZE.search(text)
        if count and each:
            kw = float(count.group(1)) * float(each.group(1))
        elif size:
            kw = float(size.group(1)) * (1000 if size.group(2).lower() == "mw" else 1)
        else:
            kw = 0.0
        place = _PLACE.search(text)
        if kw > 0 and place:
            kind = "ev_depot" if re.search(r"depot|fleet|bus", low) else "ev_workplace" if re.search(
                r"office|workplace|campus", low) else "ev_public" if re.search(r"public|fast|highway|mall", low) \
                else "ev_home"  # fmt: skip
            edit = {"op": "add_load", "at": {"place": {"label": place.group(1).strip()}}, "kva": round(kw / 0.95, 1),
                    "pf": 0.95, "consumer_class": "EV", "profile": kind}  # fmt: skip
            scenario = {"name": f"{kw:g} kW EV charging at {place.group(1).strip()}", "edits": [edit]}
            return "what_if", _with_studies({"scenario": scenario, "studies": ["powerflow", "losses_energy"]}, low,
                                            "powerflow")  # fmt: skip
    pct = _PCT.search(text)
    if (
        pct
        and re.search(r"\b(load|demand|consumption)\b", low)
        and re.search(r"\b(increase|increases|grow|grows|growth|rise|rises|up|more|add|higher|by)\b|\+", low)
    ):
        sign = -1 if re.search(r"\b(decreas\w*|reduc\w*|drop\w*|fall\w*|fell|lower\w*|down)\b", low) else 1
        factor = round(1 + sign * float(pct.group(1)) / 100, 4)
        scenario = {"name": f"Load {'+' if sign > 0 else '-'}{pct.group(1)} %", "edits": [
            {"op": "scale_load", "target": {"feeder": True}, "factor": factor}]}  # fmt: skip
        return "what_if", _with_studies({"scenario": scenario}, low, "powerflow")
    m = re.search(r"apply (?:the )?recommendation(?: (\d+))?(?: of| from)? (?:study )?(st_[a-z0-9_]+)", low)
    if m:
        return "apply_study_recommendation", {"study_id": m.group(2), "index": int(m.group(1) or 1) - 1}
    ids = re.findall(r"\bst_[a-z0-9_]+", low)
    if len(ids) == 1 and re.search(r"\b(?:re-?run|run|repeat)\b.*\bst_\w+", low):
        return "rerun_study", {"study_id": ids[0]}
    if len(ids) >= 2 and re.search(r"\bcompare\b", low):
        return "compare_studies", {"study_ids": ids[:6]}
    sub = re.search(
        r"(?:whole|entire) substation\s+([A-Za-z][\w .'-]{1,40}?)\s*(?:[?.,!]|$)|(?:all|both) feeders of"
        r"\s+(?:the\s+)?([A-Za-z][\w .'-]{1,40}?)(?:\s+substation)?\s*(?:[?.,!]|$)",
        text,
        re.IGNORECASE,
    )
    if sub:
        name = (sub.group(1) or sub.group(2)).strip()
        kind = next((k for k, rx in _EXTRA_STUDIES if re.search(rx, low)), "powerflow")
        return "run_study", {"study_type": kind, "substation": name}
    if re.search(
        r"\b(micro.?grids?|island(ed|ing)?|run (on its own|standalone|off.?grid|independently)|black.?start)\b|"
        r"batter(y|ies)\b.*\b(keep|run|supply|carry|power|back ?up)\b.*\b(during|through|for)\b.*"
        r"\b(outage|blackout|power cut|grid (loss|failure|down)|night|\d+\s*(h|hrs?|hours?))\b",
        low,
    ):
        opts: dict[str, Any] = {}
        b = re.search(
            r"\b(?:below|downstream of|behind|beyond|after|fed (?:by|from))\s+(?:the\s+)?(?:switch|section|"
            r"fuse|breaker|recloser|sectionali[sz]er|node|device)?\s*([A-Za-z0-9][\w:.\-]*)",
            text,
            re.IGNORECASE,
        )
        if b:
            opts["boundary"] = b.group(1)
        d = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|hrs?|hours?)\b", low)
        if d:
            opts["duration_h"] = int(-(-float(d.group(1)) // 1))
        elif re.search(r"\b(night|overnight)\b", low):
            opts.update(start_hour=18, duration_h=14)
        if "boundary" in opts:
            return "run_study", {"study_type": "microgrid_island", "options": opts}
    if re.search(
        r"\b8760\b|annual (energy|loss(es)?)|yearly (energy|loss(es)?)|(energy|loss(es)?|mwh)\b.*\b(per year|"
        r"a year|annual(ly)?|yearly|over (a|the) year)\b|\bhours? (a|per) year\b.*\b(volt|overload|limit)|"
        r"(how many|number of) hours\b.*\b(year|annual)|transformer (ageing|aging|loss of life)",
        low,
    ) and not re.search(r"\b(saidi|saifi|interrupt|outages? (a|per) year|not supplied|ens)\b", low):
        return "run_study", {"study_type": "yearly_energy"}
    if re.search(
        r"\barc[- ]?flash\b|\bincident energy\b|\bcal/?cm|\bppe\b|\bieee ?1584\b|\bflash (boundary|hazard)\b",
        low,
    ):
        return "run_study", {"study_type": "arc_flash"}
    if re.search(
        r"\b(coordinat\w*|miscoordinat\w*|discriminat\w*|selectivity|grading|time[- ]current|tcc|cti|"
        r"time dial|tms)\b",
        low,
    ) and re.search(
        r"\b(fuses?|relays?|reclosers?|breakers?|protection|"
        r"tcc|cti|grading|time dial|tms)\b",
        low,
    ):
        return "run_study", {"study_type": "protection_coordination"}
    motor = re.search(r"\b(motor|pump|compressor|crusher|fan)\b", low)
    if motor and re.search(r"\bstart\w*|\bdip\b|\bflicker\b|\bsag\b", low):
        opts = {}
        size = re.search(r"(\d+(?:\.\d+)?)\s*(kw|mw|hp)\b", low)
        if size:
            opts["kw"] = float(size.group(1)) * {"kw": 1.0, "mw": 1000.0, "hp": 0.746}[size.group(2)]
        node = re.search(r"\b(?:at|on)\s+node\s+([\w:.\-]+)", text, re.IGNORECASE)
        place = _PLACE.search(text[size.end() :] if size else text)
        if node:
            opts["node"] = node.group(1)
        elif place:
            opts["place"] = {"label": re.sub(r"^the\s+", "", place.group(1).strip(), flags=re.IGNORECASE)}
        starter = re.search(r"\b(dol|direct[- ]on[- ]line|star[- ]delta|auto[- ]?transformer|soft[- ]?start\w*|vfd|"
                            r"variable[- ]frequency)\b", low)  # fmt: skip
        if starter:
            w = starter.group(1)
            opts["starter"] = ("dol" if w.startswith(("dol", "direct")) else "star_delta" if w.startswith("star")
                               else "autotransformer" if w.startswith("auto") else "soft" if w.startswith("soft")
                               else "vfd")  # fmt: skip
        if re.search(r"\b(conveyor|compressor|crusher)\b", low):
            opts["load_type"] = "constant"
        if "kw" in opts and ("node" in opts or "place" in opts):
            return "run_study", {"study_type": "motor_starting", "options": opts}
    if re.search(
        r"\b(cvr|conservation voltage|regulators?|tap chang|voltage regulation|lower the voltage|capacitor switch)",
        low,
    ):
        return "run_study", {"study_type": "voltage_regulation"}
    if re.search(
        r"\b(unbalance|imbalance|unbalanced|phase balanc|balance the phases|rebalanc|neutral current)", low
    ):
        return "run_study", {"study_type": "unbalance"}
    if re.search(r"\b(harmonics?|thd|distortion|power quality|ieee ?519|resonan)", low):
        return "run_study", {"study_type": "harmonics"}
    if re.search(
        r"\b(reliability|saifi|saidi|caidi|maifi|momentary|fuse.?saving|ens\b|energy not (supplied|served)|"
        r"interruptions? (per|a) year|"
        r"outages? (per|a) year|how often .* (outage|interrupt)|where (should|to|can) .*(fuses?|reclosers?)|"
        r"(add|extra|more|new) (fuses?|reclosers?))",
        low,
    ):
        if re.search(
            r"fuse.?saving (is )?(off|disabled)|without fuse.?saving|no fuse.?saving|fuse.?blowing", low
        ):
            return "run_study", {"study_type": "reliability", "options": {"fuse_saving": False}}
        return "run_study", {"study_type": "reliability"}
    if re.search(r"\b(bess|batter(y|ies)|storage|containers?)\b", low) and re.search(
        r"\b(locations?|sites?|siting|where|optimal|optimi[sz]e|minimum|how many|number of|peak|shav|schedul|charg|siz)",
        low,
    ):
        args: dict[str, Any] = {"study_type": "bess_siting"}
        target = re.search(r"(\d+(?:\.\d+)?)\s*(%|percent)", text)
        if target and re.search(r"peak|reduc|cut|shav", low):
            args["options"] = {"target_peak_reduction_pct": float(target.group(1))}
        return "run_study", args
    if re.search(
        r"energy loss|losses over|daily loss|kwh (lost|loss)|loss(es)? (per|in a|over the) day|where are the losses",
        low,
    ):
        return "run_study", {"study_type": "losses_energy"}
    if re.search(r"\bn-1\b|\bn - 1\b|contingenc|\btrips?\b|outage|backfeed|restor", low):
        named = re.findall(r"\bsections?\s+([A-Za-z0-9][\w:.\-]*)", text)
        if named:
            return "run_study", {"study_type": "contingency_n1", "options": {"elements": named}}
        return "run_study", {"study_type": "contingency_n1"}
    if re.search(r"\bcapacitors?\b|\bcap banks?\b", low) and re.search(
        r"\b(best|where|location|locations|place|placement|install|optimal|optimi[sz]e|improve|reduce|size)",
        low,
    ):
        return "run_study", {"study_type": "capacitor_placement"}
    if re.search(
        r"\b(protective devices?|protection|breakers?|fuses?|reclosers?|switchgear)\b", low
    ) and re.search(r"fault|short.?circuit|rated|rating|adequa|clear|duty|interrupt", low):
        return "run_study", {"study_type": "protection_adequacy"}
    if rows := study_table.intent(text, low):
        return "study_table", rows
    limit = r"\b(?:limits?|violat\w*|overload\w*|critical|constrain\w*|limiting)\b"
    if re.search(r"hosting capacity|how much (more )?(pv|solar|der|generation)|maximum (pv|solar)", low) or (
        re.search(r"\b(?:pv|solar|der)\b", low)
        and re.search(limit, low)
        and re.search(r"\b(?:which|what|when)\b", low)
    ):
        return "run_study", {"study_type": "hosting_capacity"}
    if re.search(
        r"load growth|how much (more )?load|until (the )?limits?|growth (study|curve)|"
        r"maximum (?:allowable |permissible |possible )?(?:additional )?load\b.*\b(?:before|without|until)\b",
        low,
    ) or (
        re.search(limit, low) and re.search(r"\b(?:becomes?|reach\w*|overload\w*|limit\w*)\b.*\bfirst\b", low)
    ):
        return "run_study", {"study_type": "load_growth"}
    if re.search(r"\b(opendss|power ?flow study)\b", low):
        return "run_study", {"study_type": "powerflow"}
    if re.search(r"\bpower ?flow\b", low) and not re.match(r"(what|why|how|explain|define)\b", low):
        return "run_study", {"study_type": "powerflow"}
    return None


def _study_answer(r: dict[str, Any]) -> str:
    text = _study_answer_core(r)
    if r.get("network_state") == "changed":
        text += "\nThe network was changed after this study ran."
    case = current_case(r)
    if thermal := case.get("thermal"):
        text += "\nClosest thermal limit · " + thermal_margin(thermal[0]) + "."
    if note := isolation_note(case):
        text += "\n" + note
    priced = [x for x in r.get("recommendations") or [] if x.get("economics")]
    if r.get("status") == "done" and priced:
        lines = []
        for x in priced[:3]:
            e = x["economics"]
            pay = (f"pays back in {e['simple_payback_years']:g} years" if e.get("simple_payback_years")
                   else "no investment needed")  # fmt: skip
            lines.append(f"- {x['title']}: about {e['currency']} {e['annual_benefit']:,} a year, cost "
                         f"{e['currency']} {e['capex']:,}, {pay} (NPV {e['currency']} {e['npv']:,}).")  # fmt: skip
        text += "\nCost / benefit (typical tariffs and costs unless you give yours):\n" + "\n".join(lines)
    return text


def _study_answer_core(r: dict[str, Any]) -> str:
    if r.get("status") == "awaiting_approval":
        return (
            "This changes the stored network, so it needs your approval: check the card and approve it. "
            "After approval the edits are applied, the feeder is re-validated and the power flow is run again."
        )
    if "applied" in r and "feeder" in r and "study_types" not in r:
        return _applied_answer(r)
    if r.get("studies") and isinstance(r["studies"], list):
        return _compare_answer(r)
    if r.get("status") != "done":
        return r.get("message") or f"The study is {r.get('status')} (id {r.get('study_id')})."
    s = r.get("summary") or {}
    kinds = set(r.get("study_types") or [])
    if "protection_adequacy" in kinds:
        lines = [f"Protection check on **{r['feeder']}**: {s.get('devices', 0)} protective devices, highest fault "
                 f"{s.get('max_fault_ka')} kA. {s.get('devices_failing_duty', 0)} may be under-rated for the fault "
                 f"current, {s.get('devices_failing_reach', 0)} may not see a fault at the end of their zone, "
                 f"{s.get('sections_not_cleared', 0)} sections have faults that may not be cleared."]  # fmt: skip
        if s.get("ratings_assumed"):
            lines.append(f"{s['ratings_assumed']} interrupting ratings were not usable in the data and defaults were "
                         "used, and relay pickups are estimated from load: check them before acting.")  # fmt: skip
        lines += [f"- {v['rule_id']}: {v['message']}" for v in (r.get("violations_top") or [])[:5]]
        return "\n".join(lines)
    if "capacitor_placement" in kinds:
        if not s.get("banks"):
            return (
                f"No capacitor bank is proposed for **{r['feeder']}**: {s.get('no_bank_reason', 'no gain')}."
            )
        lines = [f"Capacitor placement on **{r['feeder']}**: {s['banks']} bank(s), {s.get('total_kvar')} kvar. Losses "
                 f"{s.get('losses_before_kw')} → {s.get('losses_after_kw')} kW, lowest voltage "
                 f"{s.get('min_voltage_before_pu')} → {s.get('min_voltage_after_pu')} pu."]  # fmt: skip
        for row in (r.get("table") or {}).get("rows", [])[:5]:
            lines.append(f"- {row[0]}: {row[1]} kvar ({row[2]}), losses {row[3]} kW, voltage {row[4]:+} pu")
        return "\n".join(lines)
    if "voltage_regulation" in kinds:
        lines = [
            f"Voltage regulation on **{r['feeder']}**: {s.get('regulators', 0)} regulator unit(s), "
            f"{s.get('switched_capacitors', 0)} switched capacitor(s); {s.get('tap_ops_per_day', 0)} tap changes and "
            f"{s.get('capacitor_switchings_per_day', 0)} capacitor switchings a day."
        ]
        if s.get("cvr_setpoint_pu") is not None and s.get("cvr_setpoint_pu") < s.get(
            "cvr_setpoint_today_pu", 0
        ):
            lines.append(
                f"CVR: the source can go from {s['cvr_setpoint_today_pu']} to {s['cvr_setpoint_pu']} pu, saving "
                f"{s.get('cvr_energy_saving_kwh')} kWh/day ({s.get('cvr_energy_saving_pct')}%) and "
                f"{s.get('cvr_peak_reduction_kw')} kW at peak; lowest voltage {s.get('cvr_lowest_voltage_pu')} pu."
            )
        elif s.get("cvr_note"):
            lines.append(f"CVR: no saving, {s['cvr_note']}.")
        return "\n".join(lines)
    if "unbalance" in kinds:
        cur = s.get("head_current_a") or {}
        lines = [
            f"Unbalance on **{r['feeder']}**: highest voltage unbalance factor {s.get('max_vuf_pct')}% "
            f"(limit {s.get('vuf_limit_pct', 2)}%), head currents "
            + ", ".join(f"{k} {v} A" for k, v in cur.items())
            + f" ({s.get('head_current_unbalance_pct')}% unbalance)."
        ]
        if s.get("moves"):
            lines.append(
                f"Moving {s['moves']} single-phase lateral(s) brings it to {s.get('head_current_unbalance_after_pct')}% "
                f"(checked with a power flow):"
            )
            for row in (r.get("table") or {}).get("rows", [])[:5]:
                lines.append(f"- {row[0]}: {row[1]} kW from phase {row[2]} to {row[3]}")
        return "\n".join(lines)
    if "yearly_energy" in kinds:
        return (
            f"Over a year on **{r['feeder']}** ({s.get('method')}): {s.get('energy_load_mwh')} MWh delivered, "
            f"{s.get('energy_losses_mwh')} MWh lost ({s.get('losses_pct')}%), peak {s.get('peak_kw')} kW "
            f"({s.get('peak_when')}); {s.get('hours_undervoltage', 0)} h below the voltage limit, "
            f"{s.get('hours_overload', 0)} h overloaded"
            + (f"; DER produced {s['der_energy_mwh']} MWh" if s.get("der_energy_mwh") else "")
            + ". The monthly and weekend shape is a typical profile (assumption) unless you give 8760 values."
        )
    if "microgrid_island" in kinds:
        lines = [
            f"Island below {s.get('boundary') or 'the chosen point'} on **{r['feeder']}**: "
            + ("it **holds**" if s.get("holds") else f"it does **not** hold ({s.get('reason')})")
            + f" for {s.get('duration_h')} h; island peak {s.get('island_peak_load_kw')} kW, unserved "
            f"{s.get('unserved_kwh', 0)} kWh, battery needed {s.get('battery_kw_needed')} kW / "
            f"{s.get('battery_kwh_needed')} kWh."
        ]
        for x in (r.get("recommendations") or [])[:1]:
            lines.append(f"{x['title']} (approve to add it to the network).")
        return "\n".join(lines)
    if "motor_starting" in kinds:
        lines = [
            f"Starting a {s.get('motor_kw')} kW motor ({s.get('starter')}) at {s.get('motor_node')} on "
            f"**{r['feeder']}**: dip {s.get('dip_motor_pct')}% at the motor (limit {s.get('dip_motor_limit_pct')}%), "
            f"worst customer {s.get('max_dip_others_pct')}% (limit {s.get('dip_others_limit_pct')}%); "
            f"{'it can start' if s.get('can_start') else 'it may not start'}"
            + (f", up to speed in {s['acceleration_time_s']} s" if s.get("acceleration_time_s") else "")
            + "."
        ]
        if s.get("recommended_starter") and s.get("recommended_starter") != s.get("starter"):
            lines.append(
                f"Use a {s['recommended_starter']} starter: {s.get('recommended_dip_motor_pct')}% at the motor, "
                f"{s.get('recommended_dip_others_pct')}% at customers."
            )
        elif s.get("meets_limits"):
            lines.append("The limits are met as it is.")
        return "\n".join(lines)
    if "protection_coordination" in kinds:
        return (
            f"Coordination on **{r['feeder']}**: {s.get('pairs')} device pairs checked, {s.get('miscoordinated')} "
            f"miscoordinated (worst {s.get('worst_pair')}, margin {s.get('worst_margin_s')} s), "
            f"{s.get('slow_clearing', 0)} slow to clear. {s.get('relays_to_regrade', 0)} relay(s) to re-grade; after "
            f"grading {s.get('miscoordinated_after_grading')} remain. Curves are standard ones chosen from the "
            f"ratings ({s.get('curves_assumed')} assumed) unless you give settings."
        )
    if "arc_flash" in kinds:
        return (
            f"Arc flash on **{r['feeder']}** (IEEE 1584-2018): worst {s.get('max_incident_energy_cal_cm2')} cal/cm² "
            f"at {s.get('max_location')} (cleared by {s.get('max_cleared_by')} in {s.get('max_clearing_s')} s); "
            f"{s.get('locations_over_8', 0)} location(s) above 8 cal/cm² (PPE 3+), {s.get('locations_over_40', 0)} "
            f"above 40 (no safe PPE). Gaps, distances and clearing curves are typical values."
        )
    if "harmonics" in kinds:
        if s.get("assessed") is False:
            return f"Harmonics on **{r['feeder']}**: not assessed, {s.get('reason')}."
        lines = [
            f"Harmonics on **{r['feeder']}** (harmonics up to {s.get('highest_order')}): highest voltage THD "
            f"{s.get('max_thd_pct')}% at {s.get('max_thd_node')}; {s.get('nodes_over_thd', 0)} node(s) over the "
            f"IEEE 519 THD limit, {s.get('nodes_over_individual', 0)} over the single-harmonic limit."
        ]
        if s.get("capacitors"):
            lines.append(
                f"{s['capacitors']} capacitor bank(s) checked for resonance, {s.get('resonance_risks', 0)} "
                f"close to a characteristic harmonic."
            )
        lines.append("Load spectra are typical values (assumption) unless you give them.")
        return "\n".join(lines)
    if "reliability" in kinds:
        lines = [
            f"Reliability of **{r['feeder']}** (per {s.get('basis') or 'supply point'}: {s.get('customers')}, "
            f"{s.get('supply_points')} supply points): SAIFI {s.get('saifi')} interruptions/yr, SAIDI "
            f"{s.get('saidi_h')} h/yr, CAIDI {s.get('caidi_h')} h, MAIFI {s.get('maifi')} momentary/yr, energy "
            f"not supplied {s.get('ens_kwh')} kWh/yr."
        ]
        for x in (r.get("recommendations") or [])[:1]:
            lines.append(
                f"{x['title']}: SAIDI {s.get('saidi_h')} → {s.get('saidi_after_h')} h/yr, SAIFI "
                f"{s.get('saifi')} → {s.get('saifi_after')} (approve to add them to the network)."
            )
        lines.append("Failure rates and repair times are typical values (assumption) unless you give them.")
        return "\n".join(lines)
    if "bess_siting" in kinds:
        lines = [
            f"Battery siting on **{r['feeder']}** ({s.get('solver')}): {s.get('containers')} container(s) of "
            f"{s.get('container_kw'):g} kW / {s.get('container_kwh'):g} kWh at {s.get('sites')} site(s). "
            f"Daily peak {s.get('peak_before_kw')} → {s.get('peak_after_kw')} kW "
            f"(-{s.get('peak_reduction_pct')}%), checked with 24 hourly power flows."
        ]
        for row in (r.get("table") or {}).get("rows", [])[:4]:
            lines.append(
                f"- {row[0]}: {row[1]} container(s), {row[2]:g} kW / {row[3]:g} kWh, discharge {row[4]}, "
                f"charge {row[5]}"
            )
        per = r.get("per_count") or []
        if per:
            lines.append(
                "By containers: "
                + ", ".join(f"{p['containers']} → -{p['reduction_pct']}%" for p in per)
                + "."
            )
        if s.get("hours_with_new_violations"):
            lines.append(
                f"{s['hours_with_new_violations']} hours get new limit violations with this schedule."
            )
        return "\n".join(lines)
    if "losses_energy" in kinds:
        lines = [
            f"Energy losses on **{r['feeder']}**: {s.get('energy_losses_kwh')} kWh lost of {s.get('energy_load_kwh')} "
            f"kWh delivered per day ({s.get('losses_pct_energy')}%), about {s.get('annual_losses_mwh_estimate')} MWh a "
            f"year (day x 365). Peak at {s.get('peak_hour'):02d}:00, load factor {s.get('load_factor')}."
        ]
        for row in (r.get("table") or {}).get("rows", [])[:5]:
            lines.append(f"- {row[0]}: {row[1]} kWh/day ({row[2]}%), {row[3]}")
        return "\n".join(lines)
    if "contingency_n1" in kinds:
        lines = [
            f"N-1 on **{r['feeder']}**: {s.get('contingencies')} outages tested, {s.get('ties')} tie switch(es) in "
            f"the data. {s.get('restorable')} can be fully restored through a tie, {s.get('with_unserved_load')} "
            f"leave load without supply (worst: {s.get('worst_outage')}, {s.get('worst_unserved_kw')} kW)."
        ]
        for row in (r.get("table") or {}).get("rows", [])[:5]:
            lines.append(f"- {row[0]} trips: {row[1]} kW lost, tie {row[2]}, {row[4]} kW unserved")
        return "\n".join(lines)
    if "hosting_capacity" in kinds:
        if s.get("not_assessed_reason"):
            return f"Hosting capacity on **{r['feeder']}** could not be assessed: {s['not_assessed_reason']}."
        lines = [f"PV hosting capacity on **{r['feeder']}** ({s.get('nodes_tested')} nodes): lowest "
                 f"{s.get('min_hosting_kw')} kW at {s.get('min_hosting_node')}, median {s.get('median_hosting_kw')} kW, "
                 f"highest {s.get('max_hosting_kw')} kW at {s.get('max_hosting_node')}."]  # fmt: skip
        binds = s.get("binding_limits") or {}
        if binds:
            lines.append(
                "Limit reached first: "
                + ", ".join(f"{k.replace('_', ' ')} ({v} nodes)" for k, v in binds.items())
                + "."
            )
        return "\n".join(lines)
    if "delta" in r:
        b, d = r.get("base") or {}, r["delta"]
        parts = [f"**{r.get('scenario_name') or 'Scenario'}** on **{r['feeder']}**:"]
        for res in r.get("resolved") or []:
            if res.get("place"):
                parts.append(
                    f"connected at the nearest node, {res.get('distance_m', 0):.0f} m from {res['place']}."
                )
        lines = [" ".join(parts), ""]
        for label, key, unit, digits in (("Lowest voltage", "min_voltage_pu", "pu", 3),
                                         ("Highest voltage", "max_voltage_pu", "pu", 3),
                                         ("Max line loading", "max_line_loading_pct", "%", 0)):  # fmt: skip
            if key in s and key in b:
                lines.append(f"- {label}: {b[key]:.{digits}f} → {s[key]:.{digits}f} {unit} "
                             f"({d.get(key, 0):+.{digits}f})")  # fmt: skip
        if b.get("losses_kw") is not None and s.get("losses_kw") is not None:
            before, after = b["losses_kw"], s["losses_kw"]
            lines.append(f"- Losses: {loss_text(before)} → {loss_text(after)} ({loss_text(after - before)})")
        new = r.get("violations_new") or []
        lines.append("")
        lines.append(
            f"{len(new)} new limit violation{'s' if len(new) != 1 else ''}:"
            if new
            else "No new limit violations."
        )
        lines += [f"- {v['rule_id']}: {v['message']}" for v in new[:5]]
        for rec in r.get("recommendations") or []:
            lines.append(f"- Recommendation: {rec['title']}")
    else:
        lines = [f"OpenDSS study on **{r['feeder']}**: lowest voltage {s.get('min_voltage_pu', 0):.3f} pu, "
                 f"max line loading {s.get('max_line_loading_pct', 0):.0f} %, "
                 f"losses {loss_text(s.get('losses_kw'))}, "
                 f"{s.get('violations', 0)} violations."]  # fmt: skip
        first = r.get("load_growth_first_binding_factor") or {}
        if first:
            lines.append("Limits first reached: " + ", ".join(
                f"{k} at x{v:g}" for k, v in sorted(first.items(), key=lambda kv: kv[1])) + ".")  # fmt: skip
    if r.get("assumptions"):
        lines.append(f"\n{r['assumptions']} defaults were used where the data was missing.")
    return "\n".join(lines)


def _study_followups(r: dict[str, Any]) -> list[str]:
    if r.get("status") != "done":
        return [f"Check study {r.get('study_id')}"] if r.get("study_id") else []
    out = []
    if "delta" in r:
        out.append(f"Show the loading overlay of study {r['study_id']}")
    out.append("What if load grows by 20 %?")
    return out


def _applied_answer(r: dict[str, Any]) -> str:
    lines = [f"Applied to **{r['feeder']}**:"] + [f"- {x}" for x in r["applied"]]
    lines += [f"- skipped: {x}" for x in r.get("skipped") or []]
    after = r.get("power_flow_after") or {}
    if after.get("min_voltage_pu") is not None:
        lines.append(
            f"Power flow now: lowest voltage {after['min_voltage_pu']:.3f} pu, "
            f"losses {loss_text(after.get('losses_kw'))}, "
            f"{after.get('violations', 0)} violations. Undo is available."
        )
    return "\n".join(lines)


def _compare_answer(r: dict[str, Any]) -> str:
    rows = [
        f"- {d.get('study_id')}: {', '.join(f'{k} {v}' for k, v in list((d.get('summary') or {}).items())[:5])}"
        for d in r["studies"]
    ]
    return "Studies side by side:\n" + "\n".join(rows)
