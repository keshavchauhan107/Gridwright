"""Answers of the "About" slash commands (/features, /status, /studies, /tools ...): built from live registries and
quick health checks, so they never drift from what the system really has. No model call."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from gridwright import __version__
from gridwright.agents.tools import ToolContext
from gridwright.llm.usage import summary
from gridwright.services.database import postgres_store

FEATURES: list[tuple[str, str, str]] = [
    (
        "Hierarchy",
        "Regions, sub-regions, substations and feeders; find or create them",
        "/feeders",
    ),
    (
        "Feeder design",
        "Create feeders along roads or as schematics, with DTs, RMUs and equipment from the library",
        "Create a feeder from RIVERSIDE GRID to Elm Grove with 30 DTs",
    ),
    (
        "Validation and fixes",
        "Rule book checks (topology, ratings, CIM practice, DER) and automatic fixes",
        "/validate",
    ),
    ("Quick load flow", "The platform's own load flow: voltage drop, current, losses", "/loadflow"),
    (
        "OpenDSS studies",
        "{studies} study types: power flow, growth, protection, coordination, arc flash, capacitors, "
        "hosting, batteries, losses, a year of energy, N-1, CVR, unbalance, harmonics, reliability, motor starting, "
        "microgrids",
        "/studies",
    ),
    (
        "What-if scenarios",
        "PV, batteries, generators, EV chargers, load growth, switching, outages, reconductoring, "
        "transformer uprating, capacitors, protection, phase moves - compared with today",
        "/pv 1MW Meadow View",
    ),
    (
        "Several feeders",
        "Study all feeders of a substation together; backfeed across ties",
        "/substation Ashbourne n1",
    ),
    (
        "Apply and undo",
        "Recommendations become edits after your approval; every edit can be undone",
        "/apply <study> 1",
    ),
    (
        "Cost / benefit",
        "Yearly benefit, cost, payback and NPV of each recommendation",
        "What is the payback?",
    ),
    (
        "Map and SLD",
        "Overlays coloured by study results, legends with tables, single-line diagrams",
        "/overlays",
    ),
    (
        "3D view",
        "Poles, conductors and devices as they stand in the street; distance of the conductors to the ground, streets "
        "and buildings",
        "/clearances",
    ),
    ("Imports", "CYME and CIM feeders, hand-drawn SLD photos and sketches", "Add a photo of an SLD"),
    (
        "Agents",
        "A supervisor with specialists (hierarchy, designer, validator, analyst, engineer)",
        "/agents",
    ),
]

EXAMPLES: dict[str, list[str]] = {
    "design": [
        "Create a feeder from RIVERSIDE GRID to Elm Grove with 30 single-phase DTs and 3 RMUs",
        "List feeders of RIVERSIDE GRID with more than 100 DTs",
        "Show RVSD-11KV-013272 in the schematic view",
    ],
    "check": [
        "Validate feeder RVSD-11KV-013272",
        "Fix the problems automatically",
        "Is this feeder within limits?",
    ],
    "what-if": [
        "What if I add 1 MW PV at Meadow View?",
        "What happens if load increases by 20 %?",
        "Add 50 EV chargers of 7 kW at Meadow View",
        "Add 1 MW PV at Meadow View - are the breakers still adequate?",
    ],
    "studies": [
        "Where should capacitor banks go and how much do they reduce losses?",
        "How much PV can this feeder take?",
        "Optimal BESS locations and containers to cut the peak by 15 %",
        "What are the annual energy losses?",
    ],
    "protection": [
        "Are our protective devices adequately rated for fault conditions?",
        "Are the fuses coordinated?",
        "What is the arc flash energy at the breaker?",
    ],
    "reliability": [
        "What are SAIFI and SAIDI on this feeder?",
        "Where should we add fuses to improve reliability?",
        "Can the area below SW-12 run as a microgrid for 4 hours?",
        "Run N-1 contingency on this feeder",
    ],
    "quality": [
        "Is the feeder unbalanced?",
        "What is the THD on this feeder?",
        "Can we use CVR to save energy?",
        "Can we start a 200 kW motor at the pump house?",
    ],
}

SHORTCUTS = [
    ("Enter", "send"),
    ("Shift + Enter", "new line"),
    ("/", "open the command menu"),
    ("↑ / ↓ then Enter or Tab", "pick a command"),
    ("Esc", "close the command menu"),
    ("Paste or drop an image", "attach a photo (SLD sketch)"),
    ("Mic button", "dictate"),
]


async def _ping(url: str | None, path: str = "/health", wait_s: float = 2.5) -> tuple[str, dict[str, Any]]:
    if not url:
        return "not configured", {}
    try:
        async with httpx.AsyncClient(timeout=wait_s) as client:
            r = await client.get(url.rstrip("/") + path)
        return ("up", r.json()) if r.status_code == 200 else (f"error {r.status_code}", {})
    except Exception:
        return "not reachable", {}


async def _catalogue(ctx: ToolContext) -> dict[str, Any] | None:
    s = ctx.services.settings
    if not s.study_url:
        return None
    headers = {"X-API-Key": s.study_api_key} if s.study_api_key else {}
    try:
        async with httpx.AsyncClient(timeout=3.0, headers=headers) as client:
            r = await client.get(s.study_url.rstrip("/") + "/catalogue")
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def _command_for(study: str) -> str:
    from gridwright.agents.commands import ALIAS_STUDY, BY_NAME

    alias = next((a for a, s in ALIAS_STUDY.items() if s == study and a in BY_NAME), None)
    return f"/{alias}" if alias else (f"/{study}" if study in BY_NAME else f"/study {study}")


async def render(topic: str, ctx: ToolContext, words: list[str]) -> str:
    s = ctx.services.settings
    if topic == "features":
        cat = await _catalogue(ctx)
        n = len([x for x in (cat or {}).get("studies", []) if x.get("implemented")]) or 17
        table = "\n".join(f"| **{a}** | {b.format(studies=n)} | `{c}` |" for a, b, c in FEATURES)
        return (
            f"What I can do:\n\n| Area | What | Try |\n|---|---|---|\n{table}\n\nType `/` for every command."
        )
    if topic == "status":
        db = "none: workspace file (local mode)"
        store = postgres_store(ctx.services)
        if store is not None:
            kind = "SQLite" if s.database_is_sqlite else "PostgreSQL"
            try:
                from gridwright.db.session import ping

                await asyncio.wait_for(ping(store.engine), 3)
                db = f"{kind}, connected"
            except Exception:
                db = f"{kind}, NOT reachable"
        (gs, gsi), (sv, _), (scenes, _) = await asyncio.gather(
            _ping(s.study_url), _ping(s.vision_url), _ping(s.scene_url)
        )
        h = await ctx.services.hierarchy.get()
        llm = " → ".join(s.llm_providers) if s.llm_enabled else "none (built-in planner only)"
        try:
            chunks = len(ctx.knowledge.memories())
        except Exception:
            chunks = 0
        status_rows = [
            ("Platform API", f"up · version {__version__}"),
            ("Database", db),
            ("Network data", f"{len(h.substations)} substations, {len(h.feeders)} feeders"),
            (
                "Gridwright Study (OpenDSS)",
                f"{gs}"
                + (f" · {gsi.get('engine_version', '')}" if gsi else "")
                + (f" · {s.study_url}" if s.study_url else ""),
            ),
            ("Gridwright Vision", sv + (f" · {s.vision_url}" if s.vision_url else "")),
            ("Gridwright 3D", scenes + (f" · {s.scene_url}" if s.scene_url else "")),
            ("AI models", llm),
            ("Long-term memory", f"{chunks} item(s)"),
        ]
        return "System status:\n\n| Module | State |\n|---|---|\n" + "\n".join(
            f"| {a} | {b} |" for a, b in status_rows
        )
    if topic == "studies":
        cat = await _catalogue(ctx)
        if not cat:
            from gridwright.agents.commands import STUDY_TYPES

            return "The Gridwright Study service is not reachable; study types it offers:\n" + "\n".join(
                f"- `{_command_for(t)}` - {t}" for t in STUDY_TYPES
            )
        rows = [
            f"| `{_command_for(x['study_type'])}` | {x['study_type']} | {x.get('description', '')} |"
            for x in cat["studies"]
            if x.get("implemented")
        ]
        return (
            "OpenDSS study types (each runs on today's network, or on a what-if with `with=`):\n\n"
            "| Command | Study | What it answers |\n|---|---|---|\n" + "\n".join(rows)
        )
    if topic == "scenarios":
        from gridwright.agents.followups import APPLIABLE

        cat = await _catalogue(ctx) or {}
        ops = cat.get("scenario_ops") or {}
        rows = [f"| `{op}` | {desc} | {'yes' if op in APPLIABLE else 'no'} |" for op, desc in ops.items()]
        return (
            "What-if operations (a scenario is a list of these; nothing changes in the stored network until a "
            "recommendation is applied):\n\n| Operation | What it does | Can be applied |\n|---|---|---|\n"
            + "\n".join(rows or ["| - | the Gridwright Study service is not reachable | - |"])
        )
    if topic == "overlays":
        cat = await _catalogue(ctx) or {}
        rows = [f"| `{k}` | {v} |" for k, v in (cat.get("overlays") or {}).items()]
        return (
            "Map overlays (show one with `/overlay <study id> <name>`, in 3D with `3d` after the name):\n\n"
            "| Overlay | Colours |\n|---|---|\n"
            + "\n".join(rows or ["| - | the Gridwright Study service is not reachable |"])
        )
    if topic == "rules":
        cat = await _catalogue(ctx) or {}
        rows = [f"| {k} | {v} |" for k, v in (cat.get("rules") or {}).items()]
        try:
            book = await ctx.services.rulebook.active()
            head = f"Rule book {book.version}: {len(book.rules)} validation rules (`/validate` runs them). "
        except Exception:
            head = ""
        return (
            f"{head}Study findings (rule ids in the findings panel):\n\n| Rule | Meaning |\n|---|---|\n"
            + "\n".join(rows)
        )
    if topic == "tools":
        from gridwright.agents.tools import TOOLS

        rows = [
            f"| `{t.name}` | {t.description.split('. ')[0][:110]} |"
            + (" approval" if t.needs_approval else "")
            for t in TOOLS.values()
        ]
        return f"{len(TOOLS)} tools the agents can use:\n\n| Tool | What it does |\n|---|---|\n" + "\n".join(
            rows
        )
    if topic == "agents":
        from gridwright.agents.prompts import SPECIALISTS

        rows = [
            f"| **{name}** | {', '.join(tools[:8])}{' …' if len(tools) > 8 else ''} |"
            for name, (_, tools) in SPECIALISTS.items()
        ]
        return (
            "A **supervisor** plans multi-step requests and delegates to specialists (the agents chip in the "
            "chat box shows them live):\n\n| Specialist | Tools |\n|---|---|\n"
            + "\n".join(rows)
            + "\n\nWithout an AI model the **built-in planner** answers (rules, no model)."
        )
    if topic == "model":
        if not s.llm_enabled:
            return "No AI model is configured: the built-in planner answers. Slash commands always work."
        return (
            f"AI models, tried in this order: {' → '.join(s.llm_providers)} (planner model "
            f"`{s.llm_model_planner}`). Pick one for your messages with the model chip next to Send; "
            "'Built-in planner' answers without a model."
        )
    if topic == "usage":
        usage = ctx.services.extras.get("usage")
        if usage is None:
            return "Usage metrics are not available."
        period = words[0] if words else "7d"
        ctx.ui.usage(period)  # the panel reads the figures itself and keeps them up to date
        return summary(await usage.report(period))
    if topic == "context":
        e = ctx.thread.entities
        lines = [f"- Active feeder: **{e.get('active_feeder') or 'none'}**"]
        ls = e.get("last_study")
        if ls:
            lines.append(
                f"- Latest study: `{ls.get('study_id')}` ({', '.join(ls.get('study_types') or [])}"
                + (f", {ls['scenario_name']}" if ls.get("scenario_name") else "")
                + f") - {ls.get('status')}"
            )
            for i, r in enumerate(ls.get("recs") or [], 1):
                lines.append(
                    f"  - recommendation {i}: {r['title']}"
                    + (" (can be applied)" if r.get("appliable") else "")
                )
        others = sorted(k for k in e if k not in ("active_feeder", "last_study", "last_route"))
        if others:
            lines.append(f"- Also remembered in this chat: {', '.join(others)}")
        lines.append(
            f"- Messages in this chat: {len(ctx.thread.messages)}"
            + (" (older ones summarised)" if ctx.thread.summary else "")
        )
        return "What I am working with:\n" + "\n".join(lines)
    if topic == "memory":
        try:
            items = ctx.knowledge.memories()
        except Exception:
            items = []
        if not items:
            return 'No long-term memories yet. Say "remember that ..." to add one.'
        return "Long-term memories:\n" + "\n".join(
            f"- {getattr(m, 'text', str(m))[:160]}" for m in items[:20]
        )
    if topic == "examples":
        key = words[0].lower() if words else None
        groups = {key: EXAMPLES[key]} if key in EXAMPLES else EXAMPLES
        # the questions are OpenUI cards with one button each (a click sends it); the text stays one line so the
        # list is not shown twice
        ctx.ui.examples(groups)
        hint = "" if key in EXAMPLES else f" Topics: {', '.join(EXAMPLES)} (e.g. `/examples protection`)."
        return "Things you can ask - click one to send it." + hint
    if topic == "shortcuts":
        return "Keyboard shortcuts:\n\n| Keys | Does |\n|---|---|\n" + "\n".join(
            f"| {a} | {b} |" for a, b in SHORTCUTS
        )
    if topic == "version":
        _, gsi = await _ping(s.study_url)
        from gridwright.formats.nahb import FORMAT_VERSION

        parts: list[tuple[str, Any]] = [
            ("Gridwright", __version__),
            (".nahb format", FORMAT_VERSION),
            ("Gridwright Study service", gsi.get("version", "not reachable")),
            ("OpenDSS engine", gsi.get("engine_version", "-")),
        ]
        try:
            parts.insert(2, ("Rule book", (await ctx.services.rulebook.active()).version))
        except Exception as exc:  # the store may be down: the other versions still help
            parts.insert(2, ("Rule book", f"unavailable ({type(exc).__name__})"))
        return "| Part | Version |\n|---|---|\n" + "\n".join(f"| {a} | {b} |" for a, b in parts)
    return f"Nothing to show for {topic}."
