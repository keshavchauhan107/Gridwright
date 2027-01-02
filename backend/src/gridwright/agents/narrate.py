"""What the chat shows about each tool call: a title naming what is being done to what, a one-line result,
and the live progress lines a long tool reports while it runs (the drawing reader, for one).

``run_step`` is the single place where a tool call becomes chat events and a stored step, for the LLM agents
and the built-in planner alike.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from gridwright.agents.study_table import LABELS
from gridwright.analysis.loadflow import loss_percent, loss_text

if TYPE_CHECKING:
    from gridwright.agents.tools import ToolContext


def _v(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    return str(value).strip() if value not in (None, "", []) else ""


def _feeder(args: dict[str, Any]) -> str:
    return _v(args, "feeder") or "the current feeder"


def describe(tool: str, args: dict[str, Any]) -> str:
    """Plain-language title of a tool call, e.g. 'Validating feeder RVSD-11KV-013272'."""
    a = args or {}
    match tool:
        case "hierarchy_search":
            level = _v(a, "level")
            return f"Looking up {_v(a, 'query') or 'a name'}" + (
                f" among {level}s" if level else " in the hierarchy"
            )
        case "hierarchy_overview":
            return "Reviewing the hierarchy: regions, sub-regions, substations and feeders"
        case "create_hierarchy_element":
            parent = f" under {_v(a, 'parent_code')}" if _v(a, "parent_code") else ""
            return f"Creating {_v(a, 'level') or 'element'} {_v(a, 'name')}{parent}".replace("  ", " ")
        case "update_hierarchy_element":
            return f"Updating {_v(a, 'level') or 'element'} {_v(a, 'code') or _v(a, 'name')}".strip()
        case "list_feeders":
            where = _v(a, "substation") or _v(a, "sub_region")
            more = f" with at least {a['min_transformers']} DTs" if a.get("min_transformers") else ""
            return f"Listing feeders{' of ' + where if where else ''}{more}"
        case "feeder_summary":
            return f"Summarising {_feeder(a)}"
        case "plan_route":
            start = _v(a, "from_substation") or _v(a, "from_query") or "the substation"
            end = _v(a, "to_query") or "the destination"
            return f"Planning a cable route along the roads from {start} to {end}"
        case "create_feeder":
            start = _v(a, "substation") or _v(a, "start_query") or "the substation"
            dest = _v(a, "destination_query")
            mode = "connectivity-only diagram" if a.get("mode") == "schematic" else "feeder"
            parts = [
                f"{a['dt_count']} DTs" if a.get("dt_count") is not None else "",
                f"{a['rmu_count']} RMUs" if a.get("rmu_count") else "",
            ]
            extra = ", ".join(p for p in parts if p)
            return (
                f"Designing a {mode} from {start}"
                + (f" to {dest}" if dest else "")
                + (f" ({extra})" if extra else "")
            )
        case "edit_feeder":
            n = len(a.get("commands") or [])
            return f"Editing {_feeder(a)}: {n} change{'s' if n != 1 else ''}"
        case "set_switch":
            target = _v(a, "device_id") or _v(a, "device") or f"a {_v(a, 'device_type') or 'switch'}"
            return f"{'Opening' if a.get('state') == 'open' else 'Closing'} {target} on {_feeder(a)}"
        case "undo_last_change":
            return f"Undoing the last change on {_feeder(a)}"
        case "set_feeder_status":
            return f"Marking {_feeder(a)} as {_v(a, 'status') or 'draft'}"
        case "delete_feeder":
            return f"Deleting {_feeder(a)}"
        case "rerun_study":
            return f"Running study {_v(a, 'study_id')} again on the network as it is now"
        case "apply_study_recommendation":
            n = int(a.get("index") or 0) + 1
            return (
                f"Applying recommendation {n} of study {_v(a, 'study_id')} to the stored feeder "
                "(changes the network; undo is available)"
            )
        case "validate_feeder":
            return f"Validating {_feeder(a)} against the planning rules"
        case "auto_fix":
            return f"Applying the automatic fixes on {_feeder(a)}"
        case "run_load_flow":
            return f"Running a load flow on {_feeder(a)}: voltage drop, loading, losses"
        case "check_clearances":
            return f"Measuring how far the conductors of {_feeder(a)} are from the ground and from buildings"
        case "search_equipment" | "recommend_equipment":
            what = (_v(a, "type") or "equipment").replace("_", " ")
            q = f" matching {_v(a, 'query')}" if _v(a, "query") else ""
            load = f" for {a['load_kva']} kVA" if a.get("load_kva") else ""
            verb = "Searching the catalogue for" if tool == "search_equipment" else "Choosing"
            return f"{verb} {what}{q}{load}"
        case "search_knowledge":
            return f"Checking planning standards for {_v(a, 'query') or 'the question'}"
        case "web_search":
            return f"Searching the web for {_v(a, 'query') or 'the question'}"
        case "similar_feeders":
            return "Finding existing feeders like the one described"
        case "remember":
            return "Saving a note for later conversations"
        case "recall":
            return f"Recalling notes about {_v(a, 'query')}"
        case "change_view":
            where = {"geo": "on the map", "3d": "in 3D"}.get(
                a.get("view") or "", "on the single-line diagram"
            )
            return f"Showing {_feeder(a)} {where}"
        case "export_nahb":
            what = ", ".join(a.get("feeders") or []) or _v(a, "substation") or "the network"
            return f"Preparing a .nahb file of {what}"
        case "import_sld_sketch":
            name = f" ({_v(a, 'feeder_name')})" if _v(a, "feeder_name") else ""
            return f"Reading the hand-drawn single-line diagram{name} and building it digitally"
        case "study_table":
            what = LABELS.get(_v(a, "sort"), "result").split(" (")[0]
            named = f" {', '.join(str(x) for x in a['ids'][:3])}" if a.get("ids") else ""
            return f"Reading {_v(a, 'kind') or 'elements'}{named} by {what if what.startswith('k') else what.lower()}"
        case "write_todos":
            return "Planning the steps"
        case "load_skill":
            return f"Loading the {_v(a, 'name') or 'task'} instructions"
        case "delegate":
            agent = _v(a, "agent") or "a"
            task = _v(a, "task")
            return f"Asking the {agent} specialist: {task[:120]}{'...' if len(task) > 120 else ''}"
    return tool.replace("_", " ").capitalize()


def _plain(text: str, limit: int) -> str:
    """Markdown to one plain line (no **, #, list marks or code fences), cut at a word near ``limit``."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"^\s{0,3}(#{1,6}|[-*+]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"(\*\*|__|\*|_|`)(.+?)", r"", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"", text)
    text = re.sub(r"[*_`#|>]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "…"


def summarise(tool: str, output: dict[str, Any]) -> str:
    """One line on what a tool call achieved."""
    if "error" in output:
        return f"Failed: {output['error']}"
    if output.get("status") == "awaiting_approval":
        return "Waiting for your approval"
    match tool:
        case "create_feeder":
            s, v = output.get("summary") or {}, output.get("validation") or {}
            route = output.get("route") or {}
            length = f", {route['distance_m'] / 1000:.1f} km route" if route.get("distance_m") else ""
            return (
                f"Created {output.get('feeder')}: {s.get('transformers', 0)} DTs, {s.get('sections', 0)} sections{length}; "
                f"validation {'passed' if v.get('passed') else 'found problems'}"
            )
        case "validate_feeder":
            c = output.get("counts") or {}
            verdict = "Passed" if output.get("passed") else "Failed"
            return f"{verdict}: {c.get('error', 0)} errors, {c.get('warning', 0)} warnings"
        case "import_sld_sketch":
            c = output.get("counts") or {}
            s = output.get("summary") or {}
            built = f"{s.get('sections', 0)} sections, {s.get('transformers', 0)} DTs; " if s else ""
            return (
                f"Read {output.get('equipment', 0)} symbols; {built}"
                f"{c.get('error', 0)} to resolve and {c.get('warning', 0)} to check in the review panel"
            )
        case "delegate":
            return _plain(str(output.get("report", "")), 160)
        case "list_feeders":
            return f"{output.get('count', 0)} feeders found"
        case "hierarchy_search":
            matches = output.get("matches") or []
            names = ", ".join(str(m.get("name") or m.get("code")) for m in matches[:3])
            return f"{len(matches)} matches" + (f": {names}" if names else "")
        case "plan_route":
            warn = f" ({output['warning']})" if output.get("warning") else ""
            return f"{(output.get('distance_m') or 0) / 1000:.2f} km to {output.get('to')}{warn}"
        case "feeder_summary":
            s = output.get("summary") or {}
            return f"{s.get('transformers', 0)} DTs, {s.get('sections', 0)} sections, {s.get('connected_load_kva', 0)} kVA"
        case "run_load_flow":
            return (
                f"Max voltage drop {output.get('max_voltage_drop_pct')}%, max current {output.get('max_current_a')} A, "
                f"losses {loss_text(output['losses_kw'])} ({loss_percent(output['losses_pct'])})"
            )
        case "check_clearances":
            return f"{output.get('findings', 0)} places too close, on {output.get('spans_checked', 0)} spans"
        case "create_hierarchy_element":
            created = output.get("created") or {}
            return f"{'Already existed' if output.get('existed') else 'Created'}: {created.get('name') or created.get('code')}"
        case "search_equipment":
            return f"{len(output.get('items') or [])} items found"
        case "recommend_equipment":
            recs = output.get("recommendations") or []
            return f"Recommended {recs[0]['id']}" if recs else "Nothing suitable found"
        case "search_knowledge":
            hits = output.get("results") or []
            return f"{len(hits)} references" + (f", e.g. {hits[0]['title']}" if hits else "")
        case "web_search":
            hits = output.get("results") or []
            via = {"tavily": "Tavily", "duckduckgo": "DuckDuckGo"}.get(output.get("provider", ""), "")
            sites = list(dict.fromkeys(urlparse(h.get("url", "")).netloc.removeprefix("www.") for h in hits))
            head = f"{len(hits)} result{'' if len(hits) == 1 else 's'}" + (f" via {via}" if via else "")
            return head + (
                f" from {', '.join(sites[:3])}" + (" and more" if len(sites) > 3 else "") if sites else ""
            )
        case "set_feeder_status":
            return f"{output.get('feeder')} is now {output.get('status')}"
        case "export_nahb":
            return "Download ready"
    return "Done"


async def run_step(
    ctx: ToolContext,
    agent: str,
    tool: str,
    args: dict[str, Any],
    run: Callable[[], Awaitable[dict[str, Any]]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one tool call with its chat events; returns (tool output, stored step)."""
    title = describe(tool, args)
    ctx.begin_step(tool, agent)
    await ctx.emit(
        {
            "type": "tool",
            "agent": agent,
            "name": tool,
            "tool": tool,
            "status": "running",
            "args": args,
            "title": title,
        }
    )
    started, ok = time.monotonic(), False
    try:
        output = await run()
        ok = "error" not in output
    finally:
        details = ctx.end_step()
        tracer = ctx.services.extras.get("tracer")
        if tracer is not None:  # how long the tools take, for /usage
            tracer.tool(tool, agent, round((time.monotonic() - started) * 1000), ok)
    step = {
        "agent": agent,
        "tool": tool,
        "args": args,
        "status": "error" if "error" in output else "done",
        "title": title,
        "summary": summarise(tool, output),
        "details": details,
    }
    await ctx.emit({"type": "tool", **step})
    return output, step
